#include <algorithm>
#include <atomic>
#include <boost/asio/io_context.hpp>
#include <boost/asio/signal_set.hpp>
#include <chrono>
#include <cstdint>
#include <exception>
#include <filesystem>
#include <functional>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include "pulsegate/core/version.h"
#include "pulsegate/http/config.h"
#include "pulsegate/http/health_checker.h"
#include "pulsegate/http/http_server.h"
#include "pulsegate/http/redis_quota.h"
#include "pulsegate/http/reverse_proxy.h"
#include "pulsegate/runtime/asio_runtime.h"

namespace {

void printUsage(std::ostream& output) {
    output << "PulseGate " << pulsegate::core::version() << '\n'
           << "Usage: pulsegate [--config FILE | --check-config FILE | --help | --version]\n"
           << "Without arguments, serve local routes on 127.0.0.1:8080.\n"
           << "--check-config validates YAML without listening or contacting upstreams.\n";
}

struct Options {
    std::filesystem::path path;
    bool check_only{false};
};

Options parseOptions(int argc, char* argv[]) {
    static constexpr std::pair<std::string_view, std::string_view> migrations[] = {
        {"--listen", "server.listen_host and server.listen_port"},
        {"--threads", "server.io_threads"},
        {"--proxy-upstream", "upstreams[].endpoints and routes[].path_prefix: /proxy/"},
        {"--rate-limit", "global_rate_limit.requests_per_second"},
        {"--rate-burst", "global_rate_limit.burst"},
        {"--rate-per-client", "global_rate_limit.per_client"},
        {"--proxy-rate-limit", "routes[].rate_limit.requests_per_second"},
        {"--proxy-rate-burst", "routes[].rate_limit.burst"},
        {"--proxy-rate-per-client", "routes[].rate_limit.per_client"},
    };
    Options options;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg(argv[i]);
        if (arg == "--check-config") {
            if (options.check_only) throw std::invalid_argument("duplicate --check-config");
            options.check_only = true;
            if (i + 1 == argc || std::string_view(argv[i + 1]).starts_with("--")) continue;
        } else if (arg != "--config") {
            const auto name = arg.substr(0, arg.find('='));
            if (name == "--document-root")
                throw std::invalid_argument(
                    "--document-root removed: serve static files separately");
            if (name.starts_with("--proxy-cache-"))
                throw std::invalid_argument(std::string(name) +
                                            ": response cache removed, omit this option");
            for (const auto& [flag, field] : migrations) {
                if (name == flag)
                    throw std::invalid_argument(std::string(flag) +
                                                " removed: use --config FILE with " +
                                                std::string(field));
            }
            throw std::invalid_argument("unexpected argument: " + std::string(arg));
        }
        if (!options.path.empty())
            throw std::invalid_argument("specify only one configuration file");
        if (++i == argc || std::string_view(argv[i]).empty() ||
            std::string_view(argv[i]).starts_with("--"))
            throw std::invalid_argument(std::string(arg) + " requires FILE");
        options.path = argv[i];
    }
    if (options.check_only && options.path.empty())
        throw std::invalid_argument("--check-config requires FILE");
    return options;
}

pulsegate::http::SessionLimits sessionLimitsFromConfig(
    const pulsegate::http::ServerConfig& config) {
    pulsegate::http::SessionLimits limits;
    limits.parser.max_header_bytes = config.max_header_bytes;
    limits.parser.max_body_bytes = config.max_body_bytes;
    limits.max_buffer_bytes =
        std::max(config.max_body_bytes + limits.parser.max_header_bytes, limits.read_chunk_bytes);
    limits.header_timeout = config.header_timeout;
    limits.body_timeout = config.body_timeout;
    limits.idle_timeout = config.idle_timeout;
    limits.max_connections = config.max_connections;
    return limits;
}

int run(const pulsegate::http::Config& loaded, const std::filesystem::path& path,
        std::shared_ptr<pulsegate::net::DownstreamTlsContext> tls) {
    pulsegate::runtime::AsioRuntime runtime(loaded.server.io_threads);
    std::shared_ptr<pulsegate::http::ConfigManager> manager;
    if (!path.empty()) {
        auto initial = std::make_shared<const pulsegate::http::ConfigSnapshot>(
            pulsegate::http::ConfigSnapshot{.value = loaded,
                                            .source_path = path,
                                            .loaded_at = std::chrono::system_clock::now()});
        manager = std::make_shared<pulsegate::http::ConfigManager>(runtime.context().get_executor(),
                                                                   path, std::move(initial));
    }
    auto router = pulsegate::http::HttpServer::makeDefaultRouter(loaded.global_rate_limit);
    std::vector<std::shared_ptr<pulsegate::http::HealthChecker>> health_checkers;
    std::unordered_map<std::string, pulsegate::http::ReverseProxy> proxies;
    for (const auto& upstream : loaded.upstreams) {
        pulsegate::http::ReverseProxy proxy(runtime.context().get_executor(), upstream.endpoints,
                                            upstream.proxy_limits);
        auto checker = std::make_shared<pulsegate::http::HealthChecker>(
            runtime.context().get_executor(), pulsegate::http::HealthCheckConfig{},
            upstream.endpoints, proxy.health());
        checker->start();
        health_checkers.push_back(std::move(checker));
        proxies.emplace(upstream.name, std::move(proxy));
    }
    auto observability = std::make_shared<pulsegate::http::Observability>(
        pulsegate::http::LoggerConfig{.level = pulsegate::http::parseLogLevel(loaded.logging.level),
                                      .json = loaded.logging.format == "json"});
    decltype(pulsegate::http::Route::shared_check) shared_check;
#ifdef PULSEGATE_ENABLE_REDIS
    if (loaded.redis) {
        auto quota = std::make_shared<pulsegate::http::RedisQuota>(*loaded.redis, observability);
        shared_check = [quota](std::string id, pulsegate::http::SharedRateLimitConfig limit) {
            return quota->check(std::move(id), limit);
        };
    }
#endif
    for (const auto& route : loaded.routes) {
        const auto found = proxies.find(route.upstream);
        if (found == proxies.end()) {
            throw std::logic_error("validated route references missing upstream");
        }
        const auto add = [&router, &route, &shared_check,
                          proxy = found->second](pulsegate::http::HttpMethod method) {
            router->add(
                pulsegate::http::Route{
                    .method = method,
                    .pattern = route.path_prefix,
                    .name = "config:" + route.path_prefix,
                    .prefix_match = true,
                    .handler = [proxy](pulsegate::http::RequestContext& context,
                                       pulsegate::http::HttpRequest request)
                        -> pulsegate::net::Awaitable<pulsegate::http::HttpResponse> {
                        co_return co_await proxy(context, std::move(request));
                    },
                    .shared_rate_limit = route.shared_rate_limit,
                    .shared_check = shared_check,
                    .streams_request_body = true},
                route.rate_limit);
        };
        add(pulsegate::http::HttpMethod::Get);
        add(pulsegate::http::HttpMethod::Head);
        add(pulsegate::http::HttpMethod::Post);
        add(pulsegate::http::HttpMethod::Put);
        add(pulsegate::http::HttpMethod::Delete);
    }
    const pulsegate::net::ListenConfig listen{
        .host = loaded.server.listen_host,
        .port = static_cast<std::uint16_t>(loaded.server.listen_port)};
    pulsegate::http::HttpServer server(
        runtime.context(), listen, pulsegate::http::RouterConfig{std::move(router)},
        sessionLimitsFromConfig(loaded.server), observability, std::move(tls));
    const auto endpoint = server.localEndpoint();
    const auto graceful_shutdown = loaded.server.graceful_shutdown;
    std::cout << "PulseGate listening on " << endpoint.address().to_string() << ':'
              << endpoint.port() << " (" << (path.empty() ? "defaults" : path.string()) << ")\n";

    boost::asio::signal_set signals(runtime.context(), SIGINT, SIGTERM, SIGHUP);
    // The signal handler and everything it references live until all workers join.
    std::function<void()> wait_signal;
    wait_signal = [&] {
        signals.async_wait([&](const boost::system::error_code& error, int signal) {
            if (error) return;
            if (signal == SIGHUP) {
                if (manager) {
                    manager->requestReload(
                        [manager, observability](pulsegate::http::ConfigReloadResult result) {
                            if (result.published) {
                                const auto logging = manager->snapshot()->value.logging;
                                observability->setLogging(
                                    pulsegate::http::parseLogLevel(logging.level),
                                    logging.format == "json");
                                std::cerr << "PulseGate configuration snapshot reloaded\n";
                            } else if (!result.restart_required.empty()) {
                                std::cerr << "PulseGate configuration change requires restart:";
                                for (const auto& field : result.restart_required)
                                    std::cerr << ' ' << field;
                                std::cerr << '\n';
                            } else {
                                for (const auto& issue : result.errors) {
                                    std::cerr << "PulseGate configuration reload failed: "
                                              << issue.format() << '\n';
                                }
                            }
                        },
                        [&proxies](const pulsegate::http::Config& before,
                                   const pulsegate::http::Config& after,
                                   std::function<void()> done) {
                            using pulsegate::http::ReverseProxy;
                            using pulsegate::http::PoolLimits;
                            std::vector<std::pair<ReverseProxy, PoolLimits>> updates;
                            for (std::size_t i = 0; i < after.upstreams.size(); ++i) {
                                const auto& old_pool = before.upstreams[i].proxy_limits.pool_limits;
                                const auto& upstream = after.upstreams[i];
                                const auto& new_pool = upstream.proxy_limits.pool_limits;
                                if (old_pool.max_connections != new_pool.max_connections ||
                                    old_pool.max_idle_connections != new_pool.max_idle_connections)
                                    updates.emplace_back(proxies.at(upstream.name), new_pool);
                            }
                            if (updates.empty()) {
                                done();
                                return;
                            }
                            auto remaining =
                                std::make_shared<std::atomic<std::size_t>>(updates.size());
                            for (const auto& [proxy, pool] : updates) {
                                proxy.updatePoolCapacity(pool.max_connections,
                                                         pool.max_idle_connections,
                                                         [remaining, done] {
                                                             if (remaining->fetch_sub(1) == 1)
                                                                 done();
                                                         });
                            }
                        });
                }
                wait_signal();
                return;
            }
            server.beginDrain(graceful_shutdown, [&runtime, &health_checkers, &proxies](bool) {
                for (const auto& checker : health_checkers) checker->stop();
                for (const auto& entry : proxies) entry.second.stop();
                runtime.requestStop();
            });
        });
    };
    wait_signal();
    server.start();
    runtime.start();
    runtime.join();
    return 0;
}

}  // namespace

int main(int argc, char* argv[]) {
    try {
        if (argc == 2) {
            const std::string_view arg(argv[1]);
            if (arg == "--help" || arg == "-h") {
                printUsage(std::cout);
                return 0;
            }
            if (arg == "--version") {
                std::cout << pulsegate::core::version() << '\n';
                return 0;
            }
        }
        const auto options = parseOptions(argc, argv);
        pulsegate::http::ConfigLoader loader;
        pulsegate::http::Config config;
        if (options.path.empty()) {
            auto errors = loader.validate(config);
            if (!errors.empty()) throw pulsegate::http::ConfigValidationError(std::move(errors));
        } else {
            config = loader.loadFromFile(options.path);
        }
        auto tls =
            config.server.tls ? pulsegate::net::loadDownstreamTls(*config.server.tls) : nullptr;
        if (options.check_only) {
            std::cout << "Configuration valid: " << options.path.string() << '\n';
            return 0;
        }
        return run(config, options.path, std::move(tls));
    } catch (const std::exception& error) {
        std::cerr << "PulseGate failed: " << error.what() << '\n';
        return 1;
    }
}
