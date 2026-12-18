#include "pulsegate/http/observability.h"

#include <spdlog/async_logger.h>
#include <spdlog/details/thread_pool.h>
#include <spdlog/sinks/callback_sink.h>

#include <iostream>
#include <mutex>
#include <stdexcept>
#include <utility>

namespace pulsegate::http {
namespace {

std::string jsonEscape(std::string_view value) {
    std::string result;
    result.reserve(value.size());
    for (const char character : value) {
        switch (character) {
            case '"':
                result.append("\\\"");
                break;
            case '\\':
                result.append("\\\\");
                break;
            case '\n':
                result.append("\\n");
                break;
            case '\r':
                result.append("\\r");
                break;
            case '\t':
                result.append("\\t");
                break;
            default:
                if (static_cast<unsigned char>(character) < 0x20U)
                    result.append("?");
                else
                    result.push_back(character);
        }
    }
    return result;
}

std::string formatAccess(const RequestLog& entry, bool json) {
    if (!json) {
        return "level=info request_id=" + entry.request_id + " method=" + entry.method +
               " target=" + entry.target + " status=" + std::to_string(entry.status) +
               " duration_us=" + std::to_string(entry.duration.count()) +
               " bytes_in=" + std::to_string(entry.bytes_in) +
               " bytes_out=" + std::to_string(entry.bytes_out) + " upstream=" + entry.upstream +
               " outcome=" + entry.outcome;
    }
    return "{\"level\":\"info\",\"request_id\":\"" + jsonEscape(entry.request_id) +
           "\",\"method\":\"" + jsonEscape(entry.method) + "\",\"target\":\"" +
           jsonEscape(entry.target) + "\",\"status\":" + std::to_string(entry.status) +
           ",\"duration_us\":" + std::to_string(entry.duration.count()) +
           ",\"bytes_in\":" + std::to_string(entry.bytes_in) +
           ",\"bytes_out\":" + std::to_string(entry.bytes_out) + ",\"upstream\":\"" +
           jsonEscape(entry.upstream) + "\",\"outcome\":\"" + jsonEscape(entry.outcome) + "\"}";
}

}  // namespace

struct AsyncLogger::Backend {
    explicit Backend(std::size_t capacity, Sink sink)
        : pool(std::make_shared<spdlog::details::thread_pool>(
              capacity, 1, [] {},
              [use_clog = !sink] {
                  if (use_clog) std::clog.flush();
              })) {
        if (!sink) sink = [](std::string_view line) { std::clog << line << '\n'; };
        auto output = std::make_shared<spdlog::sinks::callback_sink_st>(
            [sink = std::move(sink)](const spdlog::details::log_msg& message) {
                sink({message.payload.data(), message.payload.size()});
            });
        logger = std::make_shared<spdlog::async_logger>("access", std::move(output), pool,
                                                        spdlog::async_overflow_policy::discard_new);
    }

    // Each queued message retains its logger. Destroying the private pool
    // posts a termination marker behind those messages and joins the worker.
    std::shared_ptr<spdlog::details::thread_pool> pool;
    std::shared_ptr<spdlog::async_logger> logger;
    std::mutex submit;
};

AsyncLogger::AsyncLogger(LoggerConfig config, Sink sink) {
    if (config.queue_capacity == 0)
        throw std::invalid_argument("log queue capacity must be positive");
    setLogging(config.level, config.json);
    backend_ = std::make_unique<Backend>(config.queue_capacity, std::move(sink));
}

AsyncLogger::~AsyncLogger() = default;

bool AsyncLogger::logAccess(RequestLog entry) {
    const auto format = format_.load(std::memory_order_relaxed);
    if (format == Format::Disabled) return true;
    if (const auto query = entry.target.find('?'); query != std::string::npos)
        entry.target.resize(query);
    const auto line = formatAccess(entry, format == Format::Json);

    // spdlog reports discards per pool, not per call. Serialize producers
    // across both reads. The sink never takes this lock.
    std::scoped_lock lock(backend_->submit);
    const auto before = dropped();
    backend_->logger->log(spdlog::level::info, spdlog::string_view_t(line.data(), line.size()));
    return dropped() == before;
}

std::uint64_t AsyncLogger::dropped() const noexcept {
    return backend_->pool->discard_counter();
}

void AsyncLogger::setLogging(LogLevel level, bool json) noexcept {
    format_.store(level > LogLevel::Info ? Format::Disabled
                  : json                 ? Format::Json
                                         : Format::Text,
                  std::memory_order_relaxed);
}

Observability::Observability(LoggerConfig config, AsyncLogger::Sink sink)
    : logger_(std::move(config), std::move(sink)) {}
MetricsRegistry& Observability::metrics() noexcept {
    return metrics_;
}
AsyncLogger& Observability::logger() noexcept {
    return logger_;
}
std::string Observability::renderPrometheus() const {
    return metrics_.renderPrometheus();
}
void Observability::setLogging(LogLevel level, bool json) noexcept {
    logger_.setLogging(level, json);
}

LogLevel parseLogLevel(std::string_view value) {
    if (value == "trace") return LogLevel::Trace;
    if (value == "debug") return LogLevel::Debug;
    if (value == "info") return LogLevel::Info;
    if (value == "warn" || value == "warning") return LogLevel::Warn;
    if (value == "error") return LogLevel::Error;
    if (value == "critical") return LogLevel::Critical;
    throw std::invalid_argument(
        "logging.level must be trace, debug, info, warn, error, or critical");
}

}  // namespace pulsegate::http
