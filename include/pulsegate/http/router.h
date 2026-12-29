#pragma once

#include <atomic>
#include <boost/asio/any_io_executor.hpp>
#include <boost/asio/cancellation_signal.hpp>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include "pulsegate/http/http_parser.h"
#include "pulsegate/http/http_response.h"
#include "pulsegate/http/observability.h"
#include "pulsegate/http/rate_limiter.h"
#include "pulsegate/net/asio_types.h"

namespace pulsegate::http {

class HttpSession;
class ProxySession;

// Session owns the decoder and this source for the duration of a single handle().
struct IncomingBody {
    static constexpr std::size_t kSliceBytes = 16 * 1024;
    std::optional<std::size_t> length;  // absent for chunked input
    std::function<net::Awaitable<ParseResult>(std::string&)> read;
    std::function<void()> cancel;
};

struct RequestContext {
    net::asio::any_io_executor executor;
    std::string request_id;
    net::tcp::endpoint peer;
    std::weak_ptr<HttpSession> downstream;
    // A proxy handler registers its in-flight transaction here. HttpSession
    // invokes it only from its own executor when shutdown/close is observed.
    std::function<void(std::weak_ptr<ProxySession>)> set_current_proxy;
    std::function<net::Awaitable<bool>(std::string)> write_downstream;
    std::function<void()> cancel_downstream_write{};
    std::string route_name{"unmatched"};
    std::shared_ptr<Observability> observability{};
    std::string upstream{};
    std::string proxy_outcome{};
    net::asio::cancellation_slot quota_cancel{};
    // Set by the listener only after a successful downstream TLS handshake.
    bool downstream_tls{false};
    IncomingBody* upload{nullptr};
};

using HttpHandler = std::function<net::Awaitable<HttpResponse>(RequestContext&, HttpRequest)>;

struct Route {
    HttpMethod method{HttpMethod::Unknown};
    std::string pattern;
    std::string name;
    bool prefix_match{false};
    HttpHandler handler;
    SharedRateLimitConfig shared_rate_limit{};
    // Providers must honor Asio cancellation and never replay a timed-out debit.
    std::function<net::Awaitable<RateLimitDecision>(std::string, SharedRateLimitConfig)>
        shared_check{};
    bool streams_request_body{false};
};

class Router {
   public:
    explicit Router(std::optional<RateLimitConfig> global_rate_limit = std::nullopt);

    // Configure before serving or publish a new immutable route-table snapshot.
    void add(Route route, std::optional<RateLimitConfig> rate_limit = std::nullopt);
    [[nodiscard]] std::optional<Route> match(HttpMethod method, std::string_view target) const;
    net::Awaitable<HttpResponse> handle(RequestContext& context, HttpRequest request) const;
    [[nodiscard]] std::string nextRequestId();
    void setObservability(std::shared_ptr<Observability> observability);
    [[nodiscard]] std::shared_ptr<Observability> observability() const;
    void setReadyCallback(std::function<bool()> callback);
    [[nodiscard]] bool ready() const;

   private:
    using Routes = std::vector<Route>;
    using RouteLimiters = std::unordered_map<std::string, std::shared_ptr<RateLimiter>>;

    [[nodiscard]] static std::string_view pathPart(std::string_view target) noexcept;
    [[nodiscard]] static bool routeMatches(const Route& route, HttpMethod method,
                                           std::string_view path) noexcept;
    [[nodiscard]] static HttpResponse makeError(int status_code, std::string reason,
                                                std::string body);
    [[nodiscard]] static HttpResponse makeRateLimited(const RateLimitDecision& decision);
    [[nodiscard]] static std::string clientKey(const RequestContext& context);

    std::atomic<std::shared_ptr<const Routes>> routes_;
    std::atomic<std::shared_ptr<const RouteLimiters>> route_limiters_;
    mutable std::mutex update_mutex_;
    std::shared_ptr<RateLimiter> global_limiter_;
    std::shared_ptr<Observability> observability_;
    std::function<bool()> ready_callback_;
    std::atomic_uint64_t next_request_id_{1};
};

}  // namespace pulsegate::http
