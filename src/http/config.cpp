#include "pulsegate/http/config.h"

#include <yaml-cpp/yaml.h>

#include <algorithm>
#include <boost/asio/ip/address.hpp>
#include <boost/asio/post.hpp>
#include <charconv>
#include <cmath>
#include <exception>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>

#include "pulsegate/http/http_parser.h"

namespace pulsegate::http {
namespace {

template <typename T>
void readScalar(const YAML::Node& object, std::string_view key, std::string path, T& output,
                std::vector<ConfigError>& errors) {
    const auto node = object[std::string(key)];
    if (!node) return;
    try {
        output = node.as<T>();
    } catch (const YAML::Exception& error) {
        errors.push_back({std::move(path), error.msg});
    }
}

std::optional<RateLimitConfig> readRateLimit(const YAML::Node& node, const std::string& path,
                                             std::vector<ConfigError>& errors) {
    if (!node) return std::nullopt;
    if (!node.IsMap()) {
        errors.push_back({path, "must be a mapping"});
        return std::nullopt;
    }
    RateLimitConfig limit;
    readScalar(node, "requests_per_second", path + ".requests_per_second",
               limit.requests_per_second, errors);
    readScalar(node, "burst", path + ".burst", limit.burst, errors);
    readScalar(node, "per_client", path + ".per_client", limit.per_client, errors);
    return limit;
}

void validateRateLimit(const std::optional<RateLimitConfig>& limit, const std::string& path,
                       std::vector<ConfigError>& errors) {
    if (!limit) return;
    if (!std::isfinite(limit->requests_per_second) || limit->requests_per_second <= 0)
        errors.push_back({path + ".requests_per_second", "must be finite and positive"});
    if (!std::isfinite(limit->burst) || limit->burst <= 0)
        errors.push_back({path + ".burst", "must be finite and positive"});
}

std::chrono::milliseconds milliseconds(std::uint64_t value) {
    constexpr auto maximum =
        static_cast<std::uint64_t>(std::numeric_limits<std::chrono::milliseconds::rep>::max());
    if (value > maximum) return std::chrono::milliseconds::max();
    return std::chrono::milliseconds(static_cast<std::chrono::milliseconds::rep>(value));
}

void readMilliseconds(const YAML::Node& object, std::string_view key, std::string path,
                      std::chrono::milliseconds& output, std::vector<ConfigError>& errors) {
    std::uint64_t value = 0;
    const auto before = errors.size();
    readScalar(object, key, std::move(path), value, errors);
    if (errors.size() == before && object[std::string(key)]) output = milliseconds(value);
}

void readSharedLimit(const YAML::Node& node, const std::string& path, SharedRateLimitConfig& limit,
                     std::vector<ConfigError>& errors) {
    if (!node) return;
    if (!node.IsMap()) {
        errors.push_back({path, "must be a mapping"});
        return;
    }
    for (const auto& item : node) {
        const auto key = item.first.Scalar();
        if (key != "enabled" && key != "requests_per_second" && key != "burst" &&
            key != "timeout_ms" && key != "failure_policy") {
            errors.push_back({path + "." + key, "unknown shared rate limit field"});
        }
    }
    readScalar(node, "enabled", path + ".enabled", limit.enabled, errors);
    readScalar(node, "requests_per_second", path + ".requests_per_second",
               limit.requests_per_second, errors);
    readScalar(node, "burst", path + ".burst", limit.burst, errors);
    readMilliseconds(node, "timeout_ms", path + ".timeout_ms", limit.timeout, errors);
    std::string policy = "reject";
    readScalar(node, "failure_policy", path + ".failure_policy", policy, errors);
    if (policy == "local") {
        limit.failure_policy = SharedFailurePolicy::Local;
    } else if (policy != "reject") {
        errors.push_back({path + ".failure_policy", "expected reject or local"});
    }
}

UpstreamEndpoint endpointFromText(std::string_view value) {
    std::string_view host;
    std::string_view service;
    if (value.starts_with('[')) {
        const auto closing = value.find(']');
        if (closing == std::string_view::npos || closing + 1 >= value.size() ||
            value[closing + 1] != ':') {
            throw std::invalid_argument("IPv6 endpoint must look like [::1]:8080");
        }
        host = value.substr(1, closing - 1);
        service = value.substr(closing + 2);
    } else {
        const auto separator = value.rfind(':');
        if (separator == std::string_view::npos) {
            throw std::invalid_argument("endpoint must look like HOST:PORT");
        }
        host = value.substr(0, separator);
        service = value.substr(separator + 1);
    }
    if (host.empty() || service.empty()) throw std::invalid_argument("endpoint is incomplete");
    return {.host = std::string(host), .service = std::string(service)};
}

std::string joinErrors(const std::vector<ConfigError>& errors) {
    std::ostringstream output;
    for (const auto& error : errors) output << error.format() << '\n';
    return output.str();
}

}  // namespace

std::string ConfigError::format() const {
    return path + ": " + message;
}

ConfigValidationError::ConfigValidationError(std::vector<ConfigError> errors)
    : std::runtime_error(joinErrors(errors)), errors_(std::move(errors)) {}

const std::vector<ConfigError>& ConfigValidationError::errors() const noexcept {
    return errors_;
}

Config ConfigLoader::loadFromFile(const std::filesystem::path& path) const {
    Config config;
    std::vector<ConfigError> errors;
    YAML::Node root;
    try {
        root = YAML::LoadFile(path.string());
    } catch (const YAML::Exception& error) {
        throw ConfigValidationError({{"config", error.msg}});
    }
    if (!root || !root.IsMap()) throw ConfigValidationError({{"config", "must be a mapping"}});

    if (const auto node = root["redis"]) {
        if (!node.IsMap()) {
            errors.push_back({"redis", "must be a mapping"});
        } else {
            auto& redis = config.redis.emplace();
            for (const auto& item : node) {
                const auto key = item.first.Scalar();
                if (key != "host" && key != "port" && key != "max_pending" && key != "key_prefix")
                    errors.push_back({"redis." + key, "unknown Redis field"});
            }
            readScalar(node, "host", "redis.host", redis.host, errors);
            readScalar(node, "port", "redis.port", redis.port, errors);
            readScalar(node, "max_pending", "redis.max_pending", redis.max_pending, errors);
            readScalar(node, "key_prefix", "redis.key_prefix", redis.key_prefix, errors);
        }
    }
    if (const auto server = root["server"]) {
        if (!server.IsMap()) {
            errors.push_back({"server", "must be a mapping"});
        } else {
            readScalar(server, "listen_host", "server.listen_host", config.server.listen_host,
                       errors);
            readScalar(server, "listen_port", "server.listen_port", config.server.listen_port,
                       errors);
            readScalar(server, "io_threads", "server.io_threads", config.server.io_threads, errors);
            readMilliseconds(server, "idle_timeout_ms", "server.idle_timeout_ms",
                             config.server.idle_timeout, errors);
            readMilliseconds(server, "header_timeout_ms", "server.header_timeout_ms",
                             config.server.header_timeout, errors);
            readMilliseconds(server, "body_timeout_ms", "server.body_timeout_ms",
                             config.server.body_timeout, errors);
            readMilliseconds(server, "graceful_shutdown_ms", "server.graceful_shutdown_ms",
                             config.server.graceful_shutdown, errors);
            readScalar(server, "max_connections", "server.max_connections",
                       config.server.max_connections, errors);
            readScalar(server, "max_header_bytes", "server.max_header_bytes",
                       config.server.max_header_bytes, errors);
            readScalar(server, "max_body_bytes", "server.max_body_bytes",
                       config.server.max_body_bytes, errors);
            if (const auto node = server["tls"]; node.IsDefined()) {
                if (!node.IsMap()) {
                    errors.push_back({"server.tls", "must be a mapping; omit for plain HTTP"});
                } else {
                    auto& tls = config.server.tls.emplace();
                    for (const auto& item : node) {
                        const auto key = item.first.Scalar();
                        if (key != "certificate_chain_file" && key != "private_key_file" &&
                            key != "handshake_timeout_ms")
                            errors.push_back({"server.tls", "unknown TLS field"});
                    }
                    readScalar(node, "certificate_chain_file", "server.tls.certificate_chain_file",
                               tls.certificate_chain_file, errors);
                    readScalar(node, "private_key_file", "server.tls.private_key_file",
                               tls.private_key_file, errors);
                    readMilliseconds(node, "handshake_timeout_ms",
                                     "server.tls.handshake_timeout_ms", tls.handshake_timeout,
                                     errors);
                }
            }
            for (const auto key : {"output_high_water_bytes", "output_low_water_bytes"}) {
                if (server[key])
                    errors.push_back({std::string("server.") + key,
                                      "obsolete setting, remove this field (no replacement)"});
            }
        }
    }

    config.global_rate_limit =
        readRateLimit(root["global_rate_limit"], "global_rate_limit", errors);

    if (const auto upstreams = root["upstreams"]) {
        if (!upstreams.IsSequence()) {
            errors.push_back({"upstreams", "must be a sequence"});
        } else {
            for (std::size_t index = 0; index < upstreams.size(); ++index) {
                const auto upstream = upstreams[index];
                const auto prefix = "upstreams[" + std::to_string(index) + "]";
                if (!upstream.IsMap()) {
                    errors.push_back({prefix, "must be a mapping"});
                    continue;
                }
                UpstreamConfig parsed;
                readScalar(upstream, "name", prefix + ".name", parsed.name, errors);
                if (const auto node = upstream["public_authority"]; node.IsDefined()) {
                    if (!node.IsScalar()) {
                        errors.push_back(
                            {prefix + ".public_authority", "must be an HTTP authority"});
                    } else {
                        auto canonical =
                            canonicalPublicAuthority(node.Scalar(), config.server.tls ? 443U : 80U);
                        if (!canonical)
                            errors.push_back(
                                {prefix + ".public_authority", "invalid HTTP authority"});
                        else
                            parsed.proxy_limits.public_authority = std::move(canonical);
                    }
                }
                readMilliseconds(upstream, "connect_timeout_ms", prefix + ".connect_timeout_ms",
                                 parsed.proxy_limits.connect_timeout, errors);
                readMilliseconds(upstream, "response_timeout_ms", prefix + ".response_timeout_ms",
                                 parsed.proxy_limits.response_timeout, errors);
                readMilliseconds(upstream, "downstream_write_timeout_ms",
                                 prefix + ".downstream_write_timeout_ms",
                                 parsed.proxy_limits.downstream_write_timeout, errors);
                readScalar(upstream, "max_connections_per_endpoint",
                           prefix + ".max_connections_per_endpoint",
                           parsed.proxy_limits.pool_limits.max_connections, errors);
                if (upstream["pool_shards"])
                    errors.push_back(
                        {prefix + ".pool_shards",
                         "obsolete setting, remove this field (one pool per endpoint)"});
                auto& pool = parsed.proxy_limits.pool_limits;
                if (upstream["max_idle_connections_per_endpoint"]) {
                    readScalar(upstream, "max_idle_connections_per_endpoint",
                               prefix + ".max_idle_connections_per_endpoint",
                               pool.max_idle_connections, errors);
                } else {
                    pool.max_idle_connections =
                        std::min(pool.max_idle_connections, pool.max_connections);
                }
                const auto endpoints = upstream["endpoints"];
                if (!endpoints || !endpoints.IsSequence()) {
                    errors.push_back({prefix + ".endpoints", "must be a sequence"});
                } else {
                    for (std::size_t endpoint_index = 0; endpoint_index < endpoints.size();
                         ++endpoint_index) {
                        const auto endpoint_path =
                            prefix + ".endpoints[" + std::to_string(endpoint_index) + "]";
                        try {
                            parsed.endpoints.push_back(
                                endpointFromText(endpoints[endpoint_index].as<std::string>()));
                        } catch (const std::exception& error) {
                            errors.push_back({endpoint_path, error.what()});
                        }
                    }
                }
                config.upstreams.push_back(std::move(parsed));
            }
        }
    }

    if (const auto routes = root["routes"]) {
        if (!routes.IsSequence()) {
            errors.push_back({"routes", "must be a sequence"});
        } else {
            for (std::size_t index = 0; index < routes.size(); ++index) {
                const auto route = routes[index];
                const auto prefix = "routes[" + std::to_string(index) + "]";
                if (!route.IsMap()) {
                    errors.push_back({prefix, "must be a mapping"});
                    continue;
                }
                RouteConfig parsed;
                readScalar(route, "path_prefix", prefix + ".path_prefix", parsed.path_prefix,
                           errors);
                readScalar(route, "upstream", prefix + ".upstream", parsed.upstream, errors);
                parsed.rate_limit =
                    readRateLimit(route["rate_limit"], prefix + ".rate_limit", errors);
                readSharedLimit(route["shared_rate_limit"], prefix + ".shared_rate_limit",
                                parsed.shared_rate_limit, errors);
                if (route["cache"].IsDefined()) {
                    errors.push_back(
                        {prefix + ".cache",
                         "remove this field (response caching is no longer supported)"});
                }
                config.routes.push_back(std::move(parsed));
            }
        }
    }

    if (const auto logging = root["logging"]) {
        if (!logging.IsMap()) {
            errors.push_back({"logging", "must be a mapping"});
        } else {
            readScalar(logging, "level", "logging.level", config.logging.level, errors);
            readScalar(logging, "format", "logging.format", config.logging.format, errors);
        }
    }

    auto validation = validate(config);
    errors.insert(errors.end(), std::make_move_iterator(validation.begin()),
                  std::make_move_iterator(validation.end()));
    if (!errors.empty()) throw ConfigValidationError(std::move(errors));
    return config;
}

std::vector<ConfigError> ConfigLoader::validate(const Config& config) const {
    std::vector<ConfigError> errors;
    const auto positive = [&errors](std::string path, auto value) {
        if (value == 0) errors.push_back({std::move(path), "must be positive"});
    };
    net::ErrorCode address_error;
    (void)net::asio::ip::make_address(config.server.listen_host, address_error);
    if (address_error) errors.push_back({"server.listen_host", "must be an IPv4 or IPv6 address"});
    if (config.redis) {
        const auto& redis = *config.redis;
        if (redis.host.empty() || redis.host.find('\0') != std::string::npos)
            errors.push_back({"redis.host", "expected a host name or IP address"});
        if (redis.port == 0 || redis.port > 65535)
            errors.push_back({"redis.port", "expected 1..65535"});
        if (redis.key_prefix.empty()) errors.push_back({"redis.key_prefix", "must not be empty"});
        positive("redis.max_pending", redis.max_pending);
    }
    validateRateLimit(config.global_rate_limit, "global_rate_limit", errors);
    if (config.server.listen_port == 0 || config.server.listen_port > 65535) {
        errors.push_back({"server.listen_port", "must be between 1 and 65535"});
    }
    positive("server.io_threads", config.server.io_threads);
    positive("server.max_connections", config.server.max_connections);
    if (const auto& tls = config.server.tls) {
        const auto validFile = [](const std::string& value) {
            return !value.empty() && value.find('\0') == std::string::npos &&
                   std::filesystem::path(value).is_absolute();
        };
        if (!validFile(tls->certificate_chain_file))
            errors.push_back(
                {"server.tls.certificate_chain_file", "expected an absolute PEM file path"});
        if (!validFile(tls->private_key_file))
            errors.push_back({"server.tls.private_key_file", "expected an absolute PEM file path"});
        if (tls->handshake_timeout <= std::chrono::milliseconds::zero() ||
            tls->handshake_timeout > std::chrono::minutes(1)) {
            errors.push_back({"server.tls.handshake_timeout_ms", "must be in [1,60000]"});
        }
    }
    positive("server.max_header_bytes", config.server.max_header_bytes);
    positive("server.max_body_bytes", config.server.max_body_bytes);
    if (config.server.max_header_bytes > HttpParserLimits::kAbsoluteHeaderLimit)
        errors.push_back(
            {"server.max_header_bytes",
             "must not exceed " + std::to_string(HttpParserLimits::kAbsoluteHeaderLimit)});
    if (config.server.max_body_bytes > HttpParserLimits::kAbsoluteBodyLimit)
        errors.push_back(
            {"server.max_body_bytes",
             "must not exceed " + std::to_string(HttpParserLimits::kAbsoluteBodyLimit)});
    if (config.server.idle_timeout <= std::chrono::milliseconds::zero() ||
        config.server.header_timeout <= std::chrono::milliseconds::zero() ||
        config.server.body_timeout <= std::chrono::milliseconds::zero() ||
        config.server.graceful_shutdown <= std::chrono::milliseconds::zero()) {
        errors.push_back({"server", "timeout values must be positive"});
    }
    if (config.logging.level != "trace" && config.logging.level != "debug" &&
        config.logging.level != "info" && config.logging.level != "warn" &&
        config.logging.level != "warning" && config.logging.level != "error" &&
        config.logging.level != "critical") {
        errors.push_back({"logging.level", "must be trace, debug, info, warn, error, or critical"});
    }
    if (config.logging.format != "json" && config.logging.format != "text") {
        errors.push_back({"logging.format", "must be json or text"});
    }

    std::set<std::string> names;
    for (std::size_t index = 0; index < config.upstreams.size(); ++index) {
        const auto& upstream = config.upstreams[index];
        const auto prefix = "upstreams[" + std::to_string(index) + "]";
        if (upstream.name.empty()) errors.push_back({prefix + ".name", "must not be empty"});
        if (!names.insert(upstream.name).second) {
            errors.push_back({prefix + ".name", "must be unique"});
        }
        if (upstream.endpoints.empty())
            errors.push_back({prefix + ".endpoints", "must not be empty"});
        if (upstream.proxy_limits.public_authority &&
            !canonicalPublicAuthority(*upstream.proxy_limits.public_authority))
            errors.push_back({prefix + ".public_authority", "invalid HTTP authority"});
        const auto& pool = upstream.proxy_limits.pool_limits;
        positive(prefix + ".max_connections_per_endpoint", pool.max_connections);
        positive(prefix + ".max_idle_connections_per_endpoint", pool.max_idle_connections);
        if (pool.max_idle_connections > pool.max_connections)
            errors.push_back({prefix + ".max_idle_connections_per_endpoint",
                              "must not exceed max_connections_per_endpoint"});
        if (upstream.proxy_limits.connect_timeout.count() <= 0)
            errors.push_back({prefix + ".connect_timeout_ms", "must be positive"});
        if (upstream.proxy_limits.response_timeout.count() <= 0)
            errors.push_back({prefix + ".response_timeout_ms", "must be positive"});
        if (upstream.proxy_limits.downstream_write_timeout.count() <= 0)
            errors.push_back({prefix + ".downstream_write_timeout_ms", "must be positive"});
        std::set<std::string> endpoints;
        for (std::size_t endpoint_index = 0; endpoint_index < upstream.endpoints.size();
             ++endpoint_index) {
            const auto& endpoint = upstream.endpoints[endpoint_index];
            const auto endpoint_path =
                prefix + ".endpoints[" + std::to_string(endpoint_index) + "]";
            std::uint16_t port{};
            const auto* end = endpoint.service.data() + endpoint.service.size();
            const auto parsed = std::from_chars(endpoint.service.data(), end, port);
            if (endpoint.host.empty() || parsed.ec != std::errc{} || parsed.ptr != end || port == 0)
                errors.push_back(
                    {endpoint_path, "expected HOST:PORT with port between 1 and 65535"});
            if (!endpoints.insert(endpoint.host + ":" + endpoint.service).second) {
                errors.push_back({endpoint_path, "must not duplicate an endpoint"});
            }
        }
    }
    for (std::size_t index = 0; index < config.routes.size(); ++index) {
        const auto& route = config.routes[index];
        const auto prefix = "routes[" + std::to_string(index) + "]";
        if (route.path_prefix.empty() || route.path_prefix.front() != '/') {
            errors.push_back({prefix + ".path_prefix", "must be an absolute path prefix"});
        }
        if (!names.contains(route.upstream)) {
            errors.push_back({prefix + ".upstream", "unknown upstream \"" + route.upstream + "\""});
        }
        validateRateLimit(route.rate_limit, prefix + ".rate_limit", errors);
        const auto& shared = route.shared_rate_limit;
        const auto path = prefix + ".shared_rate_limit.";
        if (!std::isfinite(shared.requests_per_second) || shared.requests_per_second <= 0)
            errors.push_back({path + "requests_per_second", "must be finite and positive"});
        if (!std::isfinite(shared.burst) || shared.burst < 1)
            errors.push_back({path + "burst", "must be finite and at least one"});
        if (shared.timeout.count() <= 0 || shared.timeout > std::chrono::hours(24))
            errors.push_back({path + "timeout_ms", "must be between 1 and 86400000"});
        if (shared.enabled) {
#ifdef PULSEGATE_ENABLE_REDIS
            if (!config.redis) errors.push_back({path + "enabled", "requires redis.host"});
            if (shared.burst > 1e9 || shared.requests_per_second > 1e9 ||
                shared.burst / shared.requests_per_second > 31536000)
                errors.push_back(
                    {path + "burst",
                     "rate and burst must not exceed 1e9, refill must take at most one year"});
#else
            errors.push_back(
                {path + "enabled", "shared rate limiting is unavailable in this build"});
#endif
            if (shared.failure_policy == SharedFailurePolicy::Local && !route.rate_limit)
                errors.push_back(
                    {path + "failure_policy", "local fallback requires route rate_limit"});
        }
    }
    return errors;
}

ConfigManager::ConfigManager(net::asio::any_io_executor executor, std::filesystem::path path,
                             std::shared_ptr<const ConfigSnapshot> initial)
    : strand_(net::asio::make_strand(std::move(executor))), path_(std::move(path)) {
    if (!initial) throw std::invalid_argument("configuration snapshot must not be null");
    snapshot_.store(std::move(initial), std::memory_order_release);
}

ConfigManager::~ConfigManager() {
    worker_.join();
}

void ConfigManager::requestReload(ReloadHandler handler, ApplyPoolLimits apply_pool_limits) {
    const auto self = shared_from_this();
    net::asio::post(strand_, [self, handler = std::move(handler),
                              apply_pool_limits = std::move(apply_pool_limits)]() mutable {
        if (self->reload_in_progress_) {
            if (handler) {
                handler({.published = false,
                         .errors = {{"config", "reload already in progress"}},
                         .restart_required = {}});
            }
            return;
        }
        self->reload_in_progress_ = true;
        net::asio::post(self->worker_, [self, handler = std::move(handler),
                                        apply_pool_limits =
                                            std::move(apply_pool_limits)]() mutable {
            ConfigReloadResult result;
            std::shared_ptr<const ConfigSnapshot> next;
            try {
                next = std::make_shared<const ConfigSnapshot>(
                    ConfigSnapshot{.value = self->loader_.loadFromFile(self->path_),
                                   .source_path = self->path_,
                                   .loaded_at = std::chrono::system_clock::now()});
            } catch (const ConfigValidationError& error) {
                result.errors = error.errors();
            } catch (const std::exception& error) {
                result.errors.push_back({"config", error.what()});
            }
            net::asio::post(self->strand_, [self, handler = std::move(handler),
                                            apply_pool_limits = std::move(apply_pool_limits),
                                            result = std::move(result),
                                            next = std::move(next)]() mutable {
                const auto before = self->snapshot();
                if (next) {
                    result.restart_required = staticChanges(before->value, next->value);
                    if (result.restart_required.empty()) {
                        std::vector<std::string> pool_changes;
                        for (std::size_t i = 0; i < before->value.upstreams.size(); ++i) {
                            const auto& old_pool =
                                before->value.upstreams[i].proxy_limits.pool_limits;
                            const auto& new_pool =
                                next->value.upstreams[i].proxy_limits.pool_limits;
                            if (old_pool.max_connections != new_pool.max_connections ||
                                old_pool.max_idle_connections != new_pool.max_idle_connections)
                                pool_changes.push_back("upstreams[" + std::to_string(i) + "]");
                        }
                        if (pool_changes.empty()) {
                            self->snapshot_.store(std::move(next), std::memory_order_release);
                            result.published = true;
                        } else if (!apply_pool_limits) {
                            // A manager with no runtime applier cannot claim
                            // that a pool change is dynamically effective.
                            result.restart_required = std::move(pool_changes);
                        } else {
                            auto applied = [self, next, handler = std::move(handler)]() mutable {
                                net::asio::post(
                                    self->strand_,
                                    [self, next, handler = std::move(handler)]() mutable {
                                        self->snapshot_.store(std::move(next),
                                                              std::memory_order_release);
                                        self->reload_in_progress_ = false;
                                        if (handler)
                                            handler({.published = true,
                                                     .errors = {},
                                                     .restart_required = {}});
                                    });
                            };
                            try {
                                apply_pool_limits(before->value, next->value, std::move(applied));
                            } catch (...) {
                                // Submission can fail after some pools changed.
                                // Fail-stop rather than claim atomic rollback.
                                std::terminate();
                            }
                            return;
                        }
                    }
                }
                self->reload_in_progress_ = false;
                if (handler) handler(std::move(result));
            });
        });
    });
}

std::shared_ptr<const ConfigSnapshot> ConfigManager::snapshot() const noexcept {
    return snapshot_.load(std::memory_order_acquire);
}

std::vector<std::string> ConfigManager::staticChanges(const Config& before, const Config& after) {
    std::vector<std::string> changes;
    if (before.redis != after.redis) changes.push_back("redis");
    if (before.server.tls != after.server.tls) changes.push_back("server.tls");
    if (before.server.listen_host != after.server.listen_host)
        changes.push_back("server.listen_host");
    if (before.server.listen_port != after.server.listen_port)
        changes.push_back("server.listen_port");
    if (before.server.io_threads != after.server.io_threads) changes.push_back("server.io_threads");
    if (before.server.max_connections != after.server.max_connections) {
        changes.push_back("server.max_connections");
    }
    if (before.server.idle_timeout != after.server.idle_timeout ||
        before.server.header_timeout != after.server.header_timeout ||
        before.server.body_timeout != after.server.body_timeout ||
        before.server.graceful_shutdown != after.server.graceful_shutdown ||
        before.server.max_header_bytes != after.server.max_header_bytes ||
        before.server.max_body_bytes != after.server.max_body_bytes) {
        changes.push_back("server.limits");
    }
    const auto equal_rate = [](const std::optional<RateLimitConfig>& left,
                               const std::optional<RateLimitConfig>& right) {
        if (left.has_value() != right.has_value()) return false;
        if (!left) return true;
        return left->requests_per_second == right->requests_per_second &&
               left->burst == right->burst && left->per_client == right->per_client &&
               left->shard_count == right->shard_count && left->max_keys == right->max_keys &&
               left->idle_ttl == right->idle_ttl;
    };
    if (!equal_rate(before.global_rate_limit, after.global_rate_limit))
        changes.push_back("global_rate_limit");
    if (before.routes.size() != after.routes.size()) {
        changes.push_back("routes");
    } else {
        for (std::size_t index = 0; index < before.routes.size(); ++index) {
            const auto& left = before.routes[index];
            const auto& right = after.routes[index];
            if (left.path_prefix != right.path_prefix || left.upstream != right.upstream ||
                left.shared_rate_limit != right.shared_rate_limit ||
                !equal_rate(left.rate_limit, right.rate_limit)) {
                changes.push_back("routes[" + std::to_string(index) + "]");
            }
        }
    }
    const auto equal_upstream = [](const UpstreamConfig& left, const UpstreamConfig& right) {
        if (left.name != right.name || left.endpoints.size() != right.endpoints.size()) {
            return false;
        }
        if (left.proxy_limits.public_authority != right.proxy_limits.public_authority ||
            left.proxy_limits.connect_timeout != right.proxy_limits.connect_timeout ||
            left.proxy_limits.response_timeout != right.proxy_limits.response_timeout ||
            left.proxy_limits.downstream_write_timeout !=
                right.proxy_limits.downstream_write_timeout) {
            return false;
        }
        return std::equal(left.endpoints.begin(), left.endpoints.end(), right.endpoints.begin(),
                          [](const UpstreamEndpoint& first, const UpstreamEndpoint& second) {
                              return first.host == second.host && first.service == second.service;
                          });
    };
    if (before.upstreams.size() != after.upstreams.size()) {
        changes.push_back("upstreams");
    } else {
        for (std::size_t index = 0; index < before.upstreams.size(); ++index) {
            if (!equal_upstream(before.upstreams[index], after.upstreams[index])) {
                changes.push_back("upstreams[" + std::to_string(index) + "]");
            }
        }
    }
    return changes;
}

}  // namespace pulsegate::http
