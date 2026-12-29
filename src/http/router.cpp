#include "pulsegate/http/router.h"

#include <algorithm>
#include <boost/asio/bind_cancellation_slot.hpp>
#include <boost/asio/experimental/awaitable_operators.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/asio/this_coro.hpp>
#include <cmath>
#include <exception>
#include <stdexcept>
#include <string>
#include <utility>
#include <variant>

#include "pulsegate/runtime/scope_exit.h"

namespace pulsegate::http {
namespace {

std::string methodName(HttpMethod method) {
    switch (method) {
        case HttpMethod::Get:
            return "GET";
        case HttpMethod::Head:
            return "HEAD";
        case HttpMethod::Post:
            return "POST";
        case HttpMethod::Put:
            return "PUT";
        case HttpMethod::Delete:
            return "DELETE";
        case HttpMethod::Options:
            return "OPTIONS";
        case HttpMethod::Unknown:
            return "UNKNOWN";
    }
    return "UNKNOWN";
}

// Convert provider errors into a completed result so operator|| cancels the
// timer immediately. It otherwise waits for the first successful operation.
net::Awaitable<std::optional<RateLimitDecision>> checkShared(const Route& route, bool& busy) {
    try {
        co_return co_await route.shared_check(route.name, route.shared_rate_limit);
    } catch (const SharedQuotaBusy&) {
        busy = true;
        co_return std::nullopt;
    } catch (const std::exception&) {
        co_return std::nullopt;
    }
}

net::Awaitable<std::optional<RateLimitDecision>> checkWithTimeout(const Route& route,
                                                                  MetricsRegistry* metrics) {
    using namespace net::asio::experimental::awaitable_operators;
    net::asio::steady_timer timer(co_await net::asio::this_coro::executor,
                                  route.shared_rate_limit.timeout);
    bool busy = false;
    auto result = co_await (checkShared(route, busy) || timer.async_wait(net::use_awaitable));
    const auto cancellation = co_await net::asio::this_coro::cancellation_state;
    if (cancellation.cancelled() != net::asio::cancellation_type::none) {
        throw boost::system::system_error(net::asio::error::operation_aborted);
    }
    if (result.index() != 0 || std::chrono::steady_clock::now() >= timer.expiry()) {
        if (metrics) metrics->recordSharedLimit("timeout");
        co_return std::nullopt;
    }
    const auto decision = std::get<0>(result);
    if (metrics)
        metrics->recordSharedLimit(decision ? (decision->allowed ? "allowed" : "rejected")
                                            : (busy ? "busy" : "error"));
    co_return decision;
}

}  // namespace

Router::Router(std::optional<RateLimitConfig> global_rate_limit)
    : routes_(std::make_shared<const Routes>()),
      route_limiters_(std::make_shared<const RouteLimiters>()) {
    if (global_rate_limit) global_limiter_ = std::make_shared<RateLimiter>(*global_rate_limit);
}

void Router::add(Route route, std::optional<RateLimitConfig> rate_limit) {
    if (route.pattern.empty() || route.pattern.front() != '/' || route.name.empty() ||
        !route.handler) {
        throw std::invalid_argument("route requires an absolute pattern, name, and handler");
    }
    const auto& shared = route.shared_rate_limit;
    if (shared.enabled) {
        if (!route.shared_check) throw std::invalid_argument("shared limiter requires a provider");
        if (shared.failure_policy == SharedFailurePolicy::Local && !rate_limit)
            throw std::invalid_argument("local fallback requires route rate_limit");
        if (!std::isfinite(shared.requests_per_second) || shared.requests_per_second <= 0 ||
            !std::isfinite(shared.burst) || shared.burst < 1 || shared.timeout.count() <= 0 ||
            shared.timeout > std::chrono::hours(24))
            throw std::invalid_argument("invalid shared rate limit settings");
    }
    std::scoped_lock lock(update_mutex_);
    auto current = routes_.load(std::memory_order_acquire);
    auto updated = std::make_shared<Routes>(*current);
    auto current_limiters = route_limiters_.load(std::memory_order_acquire);
    auto updated_limiters = std::make_shared<RouteLimiters>(*current_limiters);
    if (rate_limit) (*updated_limiters)[route.name] = std::make_shared<RateLimiter>(*rate_limit);
    updated->push_back(std::move(route));
    // Publish the local protection before a route can depend on it for fallback.
    route_limiters_.store(std::const_pointer_cast<const RouteLimiters>(updated_limiters),
                          std::memory_order_release);
    routes_.store(std::const_pointer_cast<const Routes>(updated), std::memory_order_release);
}

void Router::setObservability(std::shared_ptr<Observability> observability) {
    std::scoped_lock lock(update_mutex_);
    observability_ = std::move(observability);
}

std::shared_ptr<Observability> Router::observability() const {
    std::scoped_lock lock(update_mutex_);
    return observability_;
}

void Router::setReadyCallback(std::function<bool()> callback) {
    std::scoped_lock lock(update_mutex_);
    ready_callback_ = std::move(callback);
}

bool Router::ready() const {
    std::scoped_lock lock(update_mutex_);
    return !ready_callback_ || ready_callback_();
}

std::optional<Route> Router::match(HttpMethod method, std::string_view target) const {
    const auto path = pathPart(target);
    const auto snapshot = routes_.load(std::memory_order_acquire);
    const auto iterator = std::find_if(
        snapshot->begin(), snapshot->end(),
        [method, path](const Route& route) { return routeMatches(route, method, path); });
    if (iterator == snapshot->end()) {
        return std::nullopt;
    }
    return *iterator;
}

net::Awaitable<HttpResponse> Router::handle(RequestContext& context, HttpRequest request) const {
    if (global_limiter_) {
        const auto decision = global_limiter_->check(clientKey(context));
        if (const auto obs = observability()) {
            obs->metrics().recordRateLimit("global", "global", decision.allowed,
                                           decision.key_capacity_exhausted);
        }
        if (!decision.allowed) {
            auto response = makeRateLimited(decision);
            response.headers.set("X-Request-Id", context.request_id);
            context.route_name = "global";
            co_return response;
        }
    }
    const auto path = pathPart(request.target);
    const auto snapshot = routes_.load(std::memory_order_acquire);
    const auto iterator = std::find_if(
        snapshot->begin(), snapshot->end(),
        [&request, path](const Route& route) { return routeMatches(route, request.method, path); });

    HttpResponse response;
    if (iterator == snapshot->end()) {
        bool path_exists = false;
        std::string allow;
        for (const auto& route : *snapshot) {
            if (route.pattern == path || (route.prefix_match && path.starts_with(route.pattern))) {
                path_exists = true;
                if (!allow.empty()) {
                    allow.append(", ");
                }
                allow.append(methodName(route.method));
            }
        }
        response = path_exists ? makeError(405, "Method Not Allowed", "method not allowed\n")
                               : makeError(404, "Not Found", "not found\n");
        if (path_exists) {
            response.headers.add("Allow", allow);
        }
    } else {
        context.route_name = iterator->name;
        const auto route_limiters = route_limiters_.load(std::memory_order_acquire);
        const auto limiter = route_limiters->find(iterator->name);
        bool allowed = true;
        std::optional<RateLimitDecision> decision;
        if (limiter != route_limiters->end()) {
            decision = limiter->second->check(clientKey(context));
            allowed = decision->allowed;
            if (const auto obs = observability()) {
                obs->metrics().recordRateLimit("route", iterator->name, allowed,
                                               decision->key_capacity_exhausted);
            }
        }
        if (allowed && iterator->shared_rate_limit.enabled) {
            const auto obs = observability();
            auto check = checkWithTimeout(*iterator, obs ? &obs->metrics() : nullptr);
            if (context.quota_cancel.is_connected()) {
                const auto clear = runtime::makeScopeExit([&] { context.quota_cancel.clear(); });
                decision = co_await net::asio::co_spawn(
                    context.executor, std::move(check),
                    net::asio::bind_cancellation_slot(context.quota_cancel, net::use_awaitable));
            } else {
                decision = co_await std::move(check);
            }
            // A local fallback has already paid for admission. Never charge twice.
            allowed =
                decision ? decision->allowed
                         : iterator->shared_rate_limit.failure_policy == SharedFailurePolicy::Local;
            if (!decision && allowed && obs) obs->metrics().recordSharedLimit("fallback");
        }
        if (!allowed) {
            response = decision ? makeRateLimited(*decision)
                                : makeError(503, "Service Unavailable",
                                            "shared rate limiter unavailable\n");
        } else {
            try {
                // Existing application handlers retain their owned complete body.
                // Only the configured proxy opts into pull-based streaming.
                if (context.upload && !iterator->streams_request_body) {
                    for (;;) {
                        std::string part;
                        const auto result = co_await context.upload->read(part);
                        if (result == ParseResult::Complete) break;
                        if (result != ParseResult::BodyReady) {
                            auto error = makeRequestError(result);
                            error.headers.set("X-Request-Id", context.request_id);
                            co_return error;
                        }
                        request.body.append(part);
                    }
                    request.headers.set("Content-Length", std::to_string(request.body.size()));
                    context.upload = nullptr;
                }
                response = co_await iterator->handler(context, std::move(request));
            } catch (...) {
                response = makeError(500, "Internal Server Error", "internal server error\n");
            }
        }
    }
    response.headers.set("X-Request-Id", context.request_id);
    co_return response;
}

std::string Router::nextRequestId() {
    return std::to_string(next_request_id_.fetch_add(1, std::memory_order_relaxed));
}

std::string_view Router::pathPart(std::string_view target) noexcept {
    const auto query = target.find('?');
    return query == std::string_view::npos ? target : target.substr(0, query);
}

bool Router::routeMatches(const Route& route, HttpMethod method, std::string_view path) noexcept {
    if (route.method != HttpMethod::Unknown && route.method != method) {
        return false;
    }
    return route.prefix_match ? path.starts_with(route.pattern) : path == route.pattern;
}

HttpResponse Router::makeError(int status_code, std::string reason, std::string body) {
    HttpResponse response;
    response.status_code = status_code;
    response.reason = std::move(reason);
    response.body = std::move(body);
    response.headers.add("Content-Type", "text/plain");
    return response;
}

HttpResponse Router::makeRateLimited(const RateLimitDecision& decision) {
    auto response = makeError(429, "Too Many Requests", "rate limit exceeded\n");
    const auto seconds = std::max(std::chrono::seconds(1),
                                  std::chrono::ceil<std::chrono::seconds>(decision.retry_after))
                             .count();
    response.headers.add("Retry-After", std::to_string(seconds));
    return response;
}

std::string Router::clientKey(const RequestContext& context) {
    return context.peer.address().is_unspecified() ? "unknown" : context.peer.address().to_string();
}

}  // namespace pulsegate::http
