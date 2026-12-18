#pragma once

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <string_view>

namespace pulsegate::http {

enum class LogLevel { Trace, Debug, Info, Warn, Error, Critical };

struct LoggerConfig {
    LogLevel level{LogLevel::Info};
    bool json{true};
    std::size_t queue_capacity{4096};
};

struct RequestLog {
    std::string request_id;
    std::string method;
    std::string target;
    int status{0};
    std::chrono::microseconds duration{};
    std::size_t bytes_in{0};
    std::size_t bytes_out{0};
    std::string upstream{};
    std::string outcome{};
};

// Producers format one line and submit without waiting for queue space.
// The sink runs on a dedicated worker.
class AsyncLogger {
   public:
    using Sink = std::function<void(std::string_view)>;

    explicit AsyncLogger(LoggerConfig config = {}, Sink sink = {});
    ~AsyncLogger();
    AsyncLogger(const AsyncLogger&) = delete;
    AsyncLogger& operator=(const AsyncLogger&) = delete;

    [[nodiscard]] bool logAccess(RequestLog entry);
    [[nodiscard]] std::uint64_t dropped() const noexcept;
    void setLogging(LogLevel level, bool json) noexcept;

   private:
    struct Backend;
    enum class Format { Disabled, Json, Text };
    std::atomic<Format> format_{Format::Disabled};
    std::unique_ptr<Backend> backend_;
};

// A low-cardinality, process-local Prometheus registry. Labels deliberately
// use method/status-class/route names, never request IDs, full targets, or IPs.
class MetricsRegistry {
   public:
    MetricsRegistry();
    ~MetricsRegistry();
    MetricsRegistry(const MetricsRegistry&) = delete;
    MetricsRegistry& operator=(const MetricsRegistry&) = delete;

    void setReady(bool ready) noexcept;
    void recordHttp(std::string_view method, int status, std::string_view route,
                    std::chrono::microseconds duration);
    void connectionAccepted();
    void connectionClosed();
    void connectionRejected(std::string_view reason);
    void recordUpstream(std::string_view upstream, std::string_view result);
    void recordConnect(std::string_view upstream, std::string_view result,
                       std::chrono::steady_clock::duration elapsed);
    void recordProxy(std::chrono::steady_clock::duration elapsed) noexcept;
    void waiterStarted() noexcept;
    void waiterFinished(std::chrono::steady_clock::duration elapsed) noexcept;
    void recordRateLimit(std::string_view scope, std::string_view route, bool allowed,
                         bool key_capacity);
    void setCircuitState(std::string_view upstream, std::string_view state);
    void setRuntimeActiveCoroutines(std::size_t value) noexcept;
    void coroutineStarted() noexcept;
    void coroutineFinished() noexcept;
    void setOutputBufferBytes(std::size_t value) noexcept;
    void addOutputBufferBytes(std::size_t value) noexcept;
    void removeOutputBufferBytes(std::size_t value) noexcept;
    void addProxyBodyFrame(std::size_t bytes) noexcept;
    void removeProxyBodyFrame(std::size_t bytes) noexcept;
    void recordSharedLimit(std::string_view outcome);
    void sharedStarted() noexcept;
    void sharedFinished(std::chrono::steady_clock::duration elapsed) noexcept;
    void recordLogDrop() noexcept;
    [[nodiscard]] std::string renderPrometheus() const;

   private:
    struct Backend;
    std::unique_ptr<Backend> backend_;
};

class Observability {
   public:
    explicit Observability(LoggerConfig config = {}, AsyncLogger::Sink sink = {});
    [[nodiscard]] MetricsRegistry& metrics() noexcept;
    [[nodiscard]] AsyncLogger& logger() noexcept;
    [[nodiscard]] std::string renderPrometheus() const;
    void setLogging(LogLevel level, bool json) noexcept;

   private:
    MetricsRegistry metrics_;
    AsyncLogger logger_;
};

[[nodiscard]] LogLevel parseLogLevel(std::string_view value);

}  // namespace pulsegate::http
