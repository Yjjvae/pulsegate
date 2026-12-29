#pragma once

#include <atomic>
#include <chrono>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "pulsegate/http/circuit_breaker.h"
#include "pulsegate/http/http_response_parser.h"
#include "pulsegate/http/router.h"
#include "pulsegate/http/upstream_endpoint.h"
#include "pulsegate/http/upstream_health.h"
#include "pulsegate/http/upstream_pool.h"
#include "pulsegate/net/deadline.h"
#include "pulsegate/net/resolve_operation.h"

namespace pulsegate::http {

struct ProxyLimits {
    HttpResponseParserLimits response_parser{};
    std::size_t read_chunk_bytes{16384};
    std::size_t max_buffer_bytes{1024 * 1024 + 32 * 1024};
    std::chrono::milliseconds dns_timeout{2000};
    std::chrono::milliseconds connect_timeout{2000};
    std::chrono::milliseconds response_timeout{5000};
    std::chrono::milliseconds downstream_write_timeout{5000};
    std::chrono::milliseconds total_timeout{10000};
    HealthThresholds health_thresholds{};
    PoolLimits pool_limits{};
    CircuitBreakerLimits circuit_breaker{};
    // Bounds active proxy transactions across all endpoints of this proxy.
    std::size_t max_in_flight_requests{1024};
    std::chrono::seconds overload_retry_after{1};
    bool count_5xx_as_health_failure{true};
    // When configured, accept only this canonical public HTTP authority and
    // synthesize X-Forwarded-Host; the upstream Host still names the endpoint.
    std::optional<std::string> public_authority{};
};

enum class ProxyState {
    Created,
    Resolving,
    Connecting,
    SendingRequest,
    ReadingResponseHeaders,
    ReadingResponseBody,
    Complete,
    Failed,
    Cancelled
};
enum class ProxyStopReason {
    None,
    DnsTimeout,
    ConnectTimeout,
    ResponseTimeout,
    DownstreamTimeout,
    TotalTimeout,
    DownstreamClosed,
    ServerShutdown,
    InternalError
};
enum class ProxyError {
    None,
    DnsFailure,
    ConnectFailure,
    ConnectTimeout,
    ResponseTimeout,
    DownstreamTimeout,
    UpstreamProtocol,
    UpstreamTruncated,
    UpstreamBodyTooLarge,
    NoHealthyUpstream,
    CircuitOpen,
    Overloaded,
    Cancelled,
    LocalFailure,
    UnsupportedRequest,
    InvalidAuthority,
    InvalidUpload
};

struct ProxyResult {
    ProxyError error{ProxyError::None};
    HttpResponse response;
    UpstreamEndpoint upstream;
    bool reusable{false};
    int upstream_status{0};
    // Zero until the downstream header write completes. A partial write
    // still forbids sending an error response (response.already_written).
    int sent_status{0};
};

// Canonical HTTP authority: DNS name, IPv4 or bracketed IPv6, optional port.
// A default HTTP port is omitted. Invalid/ambiguous names return nullopt.
[[nodiscard]] std::optional<std::string> canonicalPublicAuthority(std::string_view authority,
                                                                  unsigned default_port = 80);
[[nodiscard]] std::string serializeUpstreamRequest(
    const HttpRequest& request, const UpstreamEndpoint& upstream, const RequestContext& context,
    std::optional<std::string_view> public_authority = std::nullopt);
[[nodiscard]] HttpResponse makeProxyErrorResponse(ProxyError error);

// One transaction, serialized by the downstream Session executor.
class ProxySession : public std::enable_shared_from_this<ProxySession> {
   public:
    ProxySession(net::asio::any_io_executor executor,
                 net::asio::io_context::executor_type base_executor, UpstreamEndpoint upstream,
                 ProxyLimits limits = {}, UpstreamLease lease = {});

    // Streams a validated fixed-length or chunked downstream response after headers are
    // available. On an error after headers, it returns an already-written
    // close response; an HTTP error body must never follow partial bytes.
    net::Awaitable<ProxyResult> forward(RequestContext& context, HttpRequest request);
    void cancel(ProxyStopReason reason);
    [[nodiscard]] UpstreamLease takeLease();
    [[nodiscard]] ProxyState state() const noexcept;
    [[nodiscard]] ProxyStopReason stopReason() const noexcept;

   private:
    friend class ReverseProxy;
    // The outer transaction owns the request until both attempts have finished.
    net::Awaitable<ProxyResult> forwardUntil(RequestContext& context, const HttpRequest& request,
                                             std::chrono::steady_clock::time_point deadline);
    net::Awaitable<bool> resolve();
    net::Awaitable<bool> connect(const RequestContext& context);
    net::Awaitable<UpstreamConnection::WriteResult> sendRequest(const std::string& bytes,
                                                                bool validate_idle);
    net::Awaitable<ProxyResult> forwardResponse(RequestContext& context, bool head, bool close);
    net::Awaitable<bool> writeFrame(RequestContext& context, std::string frame);
    void cancelInExecutor(ProxyStopReason reason);
    void armPhase(std::chrono::milliseconds timeout, ProxyStopReason reason);
    void disarmTimers();
    [[nodiscard]] ProxyError errorForStopReason() const noexcept;

    net::asio::any_io_executor executor_;
    UpstreamEndpoint upstream_;
    ProxyLimits limits_;
    std::shared_ptr<UpstreamConnection> connection_;
    std::optional<UpstreamLease> lease_;
    std::shared_ptr<net::Deadline> phase_deadline_;
    std::shared_ptr<net::Deadline> total_deadline_;
    std::function<void()> cancel_write_;
    bool writing_{false};
    bool reading_upload_{false};
    std::function<void()> cancel_upload_;
    net::Buffer input_;
    HttpResponseParser parser_;
    std::shared_ptr<net::ResolveOperation> lookup_;
    net::tcp::resolver::results_type resolved_;
    ProxyState state_{ProxyState::Created};
    ProxyStopReason stop_reason_{ProxyStopReason::None};
};

// Router handler with lock-free round-robin selection and immutable health
// snapshots. Connection pooling is introduced alongside this stage.
class ReverseProxy {
   public:
    ReverseProxy(net::asio::io_context::executor_type executor,
                 std::vector<UpstreamEndpoint> upstreams, ProxyLimits limits = {});
    net::Awaitable<HttpResponse> operator()(RequestContext& context, HttpRequest request) const;
    [[nodiscard]] std::shared_ptr<HealthStateStore> health() const noexcept;
    // Change only pool capacities; preserve endpoint resources and health.
    void updatePoolCapacity(std::size_t connections, std::size_t idle_connections,
                            std::function<void()> applied) const;
    void stop() const;

   private:
    net::Awaitable<ProxyResult> tryEndpoint(RequestContext& context, const HttpRequest& request,
                                            std::size_t index, std::uint64_t generation,
                                            std::chrono::steady_clock::time_point deadline) const;
    struct State {
        State(net::asio::io_context::executor_type executor, std::vector<UpstreamEndpoint> values,
              ProxyLimits configured_limits)
            : base_executor(executor),
              upstreams(std::move(values)),
              limits(std::move(configured_limits)),
              pool_creation_limits(limits.pool_limits) {}
        net::asio::io_context::executor_type base_executor;
        std::vector<UpstreamEndpoint> upstreams;
        ProxyLimits limits;
        std::shared_ptr<HealthStateStore> health;
        std::vector<std::shared_ptr<CircuitBreaker>> circuits;
        [[nodiscard]] std::shared_ptr<UpstreamPool> poolFor(std::size_t index);
        mutable std::mutex pools_mutex;
        // Capacity for endpoints whose pool has not been constructed yet.
        // Protected by pools_mutex; transaction limits remain immutable.
        PoolLimits pool_creation_limits;
        bool stopping{false};
        std::vector<std::shared_ptr<UpstreamPool>> pools;
        std::atomic<std::size_t> next{0};
        std::atomic<std::size_t> in_flight{0};
    };
    std::shared_ptr<State> state_;
};

}  // namespace pulsegate::http
