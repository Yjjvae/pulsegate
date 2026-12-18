#include <prometheus/counter.h>
#include <prometheus/gauge.h>
#include <prometheus/histogram.h>
#include <prometheus/registry.h>
#include <prometheus/text_serializer.h>

#include <algorithm>
#include <map>
#include <mutex>

#include "pulsegate/http/observability.h"

namespace pulsegate::http {
namespace {
using namespace prometheus;
const Histogram::BucketBoundaries buckets{0.001, 0.005, 0.025, 0.1, 1.0};

double seconds(std::chrono::steady_clock::duration elapsed) {
    return std::chrono::duration<double>(elapsed).count();
}

// Family::Add allocates a new metric even for an existing label set. Cache
// handles only, never values. The registry owns all series for its lifetime.
template <class T>
class Series {
   public:
    explicit Series(Family<T>& family) : family_(family) {}
    template <class... Args>
    T& get(const Labels& labels, const Args&... args) {
        std::scoped_lock lock(mutex_);
        auto& metric = handles_[labels];
        if (!metric) metric = &family_.Add(labels, args...);
        return *metric;
    }

   private:
    Family<T>& family_;
    std::mutex mutex_;
    std::map<Labels, T*> handles_;
};
}  // namespace

struct MetricsRegistry::Backend {
    Registry registry;
    Family<Counter>& counter(const char* name, const char* help) {
        return BuildCounter().Name(name).Help(help).Register(registry);
    }
    Family<Gauge>& gauge(const char* name, const char* help) {
        return BuildGauge().Name(name).Help(help).Register(registry);
    }
    Family<Histogram>& histogram(const char* name, const char* help) {
        return BuildHistogram().Name(name).Help(help).Register(registry);
    }

    Gauge& ready = gauge("pulsegate_ready", "Gateway readiness.").Add({});
    Series<Counter> requests{counter("pulsegate_http_requests_total", "Total HTTP requests.")};
    Series<Histogram> duration{
        histogram("pulsegate_http_request_duration_seconds", "HTTP request duration.")};
    Series<Counter> rejected{
        counter("pulsegate_rejected_connections_total", "Rejected downstream connections.")};
    Series<Counter> upstream{
        counter("pulsegate_upstream_requests_total", "Upstream attempts and local rejections.")};
    Series<Histogram> connect{histogram("pulsegate_upstream_connect_duration_seconds",
                                        "TCP connect duration, excluding DNS and reuse.")};
    Histogram& proxy =
        histogram("pulsegate_proxy_duration_seconds", "Proxy handler duration including retries.")
            .Add({}, buckets);
    Histogram& wait = histogram("pulsegate_upstream_pool_wait_duration_seconds",
                                "Time spent in the upstream pool queue.")
                          .Add({}, buckets);
    Series<Counter> rate{counter("pulsegate_rate_limit_requests_total",
                                 "Limiter decisions. Key capacity is a subset of rejections.")};
    Series<Counter> limited{
        counter("pulsegate_rate_limit_rejections_total", "Rate limit rejections by route.")};
    Series<Gauge> circuit{gauge("pulsegate_circuit_state", "Current circuit state.")};
    Gauge& active = gauge("pulsegate_active_connections", "Active downstream connections.").Add({});
    Counter& accepted =
        counter("pulsegate_accepted_connections_total", "Accepted downstream connections.").Add({});
    Gauge& coroutines = gauge("pulsegate_runtime_active_coroutines", "Active coroutines.").Add({});
    Gauge& waiters = gauge("pulsegate_upstream_pool_waiters", "Queued pool acquisitions.").Add({});
    Gauge& output = gauge("pulsegate_output_buffer_bytes", "Pending output bytes.").Add({});
    Gauge& frames =
        gauge("pulsegate_proxy_body_frame_bytes", "Pending proxy body frame bytes.").Add({});
    Gauge& peak =
        gauge("pulsegate_proxy_body_frame_peak_bytes", "Peak pending proxy body frame bytes.")
            .Add({});
    Series<Counter> shared{
        counter("pulsegate_shared_limit_total", "Shared quota decisions and fallback events.")};
    Gauge& pending = gauge("pulsegate_shared_limit_pending", "Outstanding Redis checks.").Add({});
    Histogram& redis = histogram("pulsegate_shared_limit_duration_seconds",
                                 "Redis quota check latency including transport.")
                           .Add({}, buckets);
    Counter& drops =
        counter("pulsegate_logs_dropped_total", "Access logs dropped on full queue.").Add({});
    std::mutex frame_mutex;
    std::mutex circuit_mutex;
};

MetricsRegistry::MetricsRegistry() : backend_(std::make_unique<Backend>()) {
    for (const auto* scope : {"global", "route"}) {
        for (const auto* outcome : {"allowed", "rejected", "key_capacity"}) {
            backend_->rate.get({{"scope", scope}, {"outcome", outcome}});
        }
    }
}
MetricsRegistry::~MetricsRegistry() = default;
void MetricsRegistry::setReady(bool ready) noexcept {
    backend_->ready.Set(ready ? 1 : 0);
}
void MetricsRegistry::recordHttp(std::string_view method, int status, std::string_view route,
                                 std::chrono::microseconds duration) {
    const Labels labels{{"method", std::string(method)},
                        {"status_class", std::to_string(std::clamp(status / 100, 0, 9)) + "xx"},
                        {"route", std::string(route)}};
    backend_->requests.get(labels).Increment();
    backend_->duration.get(labels, buckets).Observe(seconds(duration));
}
void MetricsRegistry::connectionAccepted() {
    backend_->accepted.Increment();
    backend_->active.Increment();
}
void MetricsRegistry::connectionClosed() {
    backend_->active.Decrement();
}
void MetricsRegistry::connectionRejected(std::string_view reason) {
    backend_->rejected.get({{"reason", std::string(reason)}}).Increment();
}
void MetricsRegistry::recordUpstream(std::string_view upstream, std::string_view result) {
    backend_->upstream.get({{"upstream", std::string(upstream)}, {"result", std::string(result)}})
        .Increment();
}
void MetricsRegistry::recordConnect(std::string_view upstream, std::string_view result,
                                    std::chrono::steady_clock::duration elapsed) {
    backend_->connect
        .get({{"upstream", std::string(upstream)}, {"result", std::string(result)}}, buckets)
        .Observe(seconds(elapsed));
}
void MetricsRegistry::recordProxy(std::chrono::steady_clock::duration elapsed) noexcept {
    backend_->proxy.Observe(seconds(elapsed));
}
void MetricsRegistry::waiterStarted() noexcept {
    backend_->waiters.Increment();
}
void MetricsRegistry::waiterFinished(std::chrono::steady_clock::duration elapsed) noexcept {
    backend_->waiters.Decrement();
    backend_->wait.Observe(seconds(elapsed));
}
void MetricsRegistry::recordRateLimit(std::string_view scope, std::string_view route, bool allowed,
                                      bool key_capacity) {
    const auto count = [&](const char* outcome) {
        backend_->rate.get({{"scope", std::string(scope)}, {"outcome", outcome}}).Increment();
    };
    count(allowed ? "allowed" : "rejected");
    if (!allowed) {
        backend_->limited.get({{"route", std::string(route)}}).Increment();
        if (key_capacity) count("key_capacity");
    }
}
void MetricsRegistry::setCircuitState(std::string_view upstream, std::string_view state) {
    std::scoped_lock lock(backend_->circuit_mutex);
    for (const auto* candidate : {"closed", "open", "half_open"}) {
        backend_->circuit.get({{"upstream", std::string(upstream)}, {"state", candidate}})
            .Set(state == candidate ? 1 : 0);
    }
}
void MetricsRegistry::setRuntimeActiveCoroutines(std::size_t value) noexcept {
    backend_->coroutines.Set(static_cast<double>(value));
}
void MetricsRegistry::coroutineStarted() noexcept {
    backend_->coroutines.Increment();
}
void MetricsRegistry::coroutineFinished() noexcept {
    backend_->coroutines.Decrement();
}
void MetricsRegistry::setOutputBufferBytes(std::size_t value) noexcept {
    backend_->output.Set(static_cast<double>(value));
}
void MetricsRegistry::addOutputBufferBytes(std::size_t value) noexcept {
    backend_->output.Increment(static_cast<double>(value));
}
void MetricsRegistry::removeOutputBufferBytes(std::size_t value) noexcept {
    backend_->output.Decrement(static_cast<double>(value));
}
void MetricsRegistry::addProxyBodyFrame(std::size_t bytes) noexcept {
    std::scoped_lock lock(backend_->frame_mutex);
    backend_->frames.Increment(static_cast<double>(bytes));
    backend_->peak.Set(std::max(backend_->peak.Value(), backend_->frames.Value()));
}
void MetricsRegistry::removeProxyBodyFrame(std::size_t bytes) noexcept {
    std::scoped_lock lock(backend_->frame_mutex);
    backend_->frames.Decrement(static_cast<double>(bytes));
}
void MetricsRegistry::recordSharedLimit(std::string_view outcome) {
    backend_->shared.get({{"outcome", std::string(outcome)}}).Increment();
}
void MetricsRegistry::sharedStarted() noexcept {
    backend_->pending.Increment();
}
void MetricsRegistry::sharedFinished(std::chrono::steady_clock::duration elapsed) noexcept {
    backend_->pending.Decrement();
    backend_->redis.Observe(seconds(elapsed));
}
void MetricsRegistry::recordLogDrop() noexcept {
    backend_->drops.Increment();
}
std::string MetricsRegistry::renderPrometheus() const {
    // Collect all three circuit states together. Serialize outside the lock.
    std::unique_lock lock(backend_->circuit_mutex);
    const auto snapshot = backend_->registry.Collect();
    lock.unlock();
    return TextSerializer{}.Serialize(snapshot);
}

}  // namespace pulsegate::http
