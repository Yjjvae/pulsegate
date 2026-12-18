#include "pulsegate/http/observability.h"

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <future>
#include <latch>
#include <string>
#include <vector>

namespace pulsegate::http {
namespace {

TEST(AsyncLoggerTest, PreservesAccessFieldsAndStripsQueryInBothFormats) {
    for (bool json : {true, false}) {
        std::string line;
        {
            AsyncLogger logger({.json = json}, [&](std::string_view value) { line = value; });
            EXPECT_TRUE(logger.logAccess({.request_id = "req-42",
                                          .method = "GET",
                                          .target = "/api/{item}?token=secret",
                                          .status = 200,
                                          .duration = std::chrono::microseconds(123),
                                          .bytes_in = 4,
                                          .bytes_out = 32,
                                          .upstream = "demo:9000",
                                          .outcome = "complete"}));
        }
        EXPECT_EQ(
            line,
            json
                ? R"({"level":"info","request_id":"req-42","method":"GET","target":"/api/{item}","status":200,"duration_us":123,"bytes_in":4,"bytes_out":32,"upstream":"demo:9000","outcome":"complete"})"
                : "level=info request_id=req-42 method=GET target=/api/{item} status=200 "
                  "duration_us=123 bytes_in=4 bytes_out=32 upstream=demo:9000 outcome=complete");
    }
}

TEST(AsyncLoggerTest, ReloadFiltersNewEntriesAndShutdownDrainsInSubmissionFormat) {
    std::promise<void> started;
    std::promise<void> release;
    auto gate = release.get_future();
    std::vector<std::string> lines;
    {
        AsyncLogger logger({.queue_capacity = 2}, [&](std::string_view line) {
            lines.emplace_back(line);
            if (lines.size() == 1) {
                started.set_value();
                gate.wait();
            }
        });
        EXPECT_TRUE(logger.logAccess({.request_id = "first", .method = "GET", .target = "/"}));
        started.get_future().wait();
        EXPECT_TRUE(logger.logAccess({.request_id = "quoted\"", .method = "GET", .target = "/"}));
        logger.setLogging(LogLevel::Warn, false);
        EXPECT_TRUE(logger.logAccess({.request_id = "filtered", .method = "GET", .target = "/"}));
        logger.setLogging(LogLevel::Info, false);
        EXPECT_TRUE(logger.logAccess({.request_id = "text", .method = "GET", .target = "/"}));
        EXPECT_FALSE(logger.logAccess({.request_id = "dropped", .method = "GET", .target = "/"}));
        EXPECT_EQ(logger.dropped(), 1U);
        release.set_value();
    }
    ASSERT_EQ(lines.size(), 3U);
    EXPECT_NE(lines[0].find(R"("request_id":"first")"), std::string::npos);
    EXPECT_NE(lines[1].find(R"("request_id":"quoted\"")"), std::string::npos);
    EXPECT_TRUE(lines[2].starts_with("level=info request_id=text "));
}

TEST(AsyncLoggerTest, ConcurrentProducersReportOnlyTheirOwnDropsWithBlockedSink) {
    std::promise<void> started;
    std::promise<void> release;
    auto gate = release.get_future();
    std::vector<std::string> lines;
    std::vector<std::string> accepted;
    {
        AsyncLogger logger({.queue_capacity = 4}, [&](std::string_view line) {
            lines.emplace_back(line);
            if (lines.size() == 1) {
                started.set_value();
                gate.wait();
            }
        });
        EXPECT_TRUE(logger.logAccess({.request_id = "first", .method = "GET", .target = "/"}));
        started.get_future().wait();
        std::latch start(1);
        std::vector<std::future<bool>> submissions;
        for (int i = 0; i < 16; ++i) {
            submissions.push_back(std::async(std::launch::async, [&, i] {
                start.wait();
                return logger.logAccess(
                    {.request_id = std::to_string(i), .method = "GET", .target = "/"});
            }));
        }
        start.count_down();
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
        for (auto& f : submissions) EXPECT_EQ(f.wait_until(deadline), std::future_status::ready);
        release.set_value();
        for (std::size_t i = 0; i < submissions.size(); ++i)
            if (submissions[i].get()) accepted.push_back(std::to_string(i));
        EXPECT_EQ(accepted.size(), 4U);
        EXPECT_EQ(logger.dropped(), 12U);
    }
    ASSERT_EQ(lines.size(), 5U);
    for (const auto& id : accepted) {
        EXPECT_TRUE(std::any_of(lines.begin(), lines.end(), [&](const auto& line) {
            return line.find("\"request_id\":\"" + id + "\"") != std::string::npos;
        }));
    }
}

TEST(AsyncLoggerTest, UsesBoundedQueueAndCountsDroppedAccessLogs) {
    std::promise<void> sink_started;
    std::promise<void> release_sink;
    const auto release = release_sink.get_future().share();
    std::atomic_bool first{true};
    AsyncLogger logger({.level = LogLevel::Info, .json = true, .queue_capacity = 1},
                       [&first, &sink_started, release](std::string_view) mutable {
                           if (first.exchange(false)) {
                               sink_started.set_value();
                               release.wait();
                           }
                       });

    EXPECT_TRUE(logger.logAccess({.request_id = "first", .method = "GET", .target = "/livez"}));
    sink_started.get_future().wait();
    EXPECT_TRUE(logger.logAccess({.request_id = "second", .method = "GET", .target = "/readyz"}));
    EXPECT_FALSE(logger.logAccess({.request_id = "third", .method = "GET", .target = "/metrics"}));
    EXPECT_EQ(logger.dropped(), 1U);
    release_sink.set_value();
}

TEST(AsyncLoggerTest, OmitsCacheFromBothAccessLogFormats) {
    for (const bool json : {true, false}) {
        std::string output;
        {
            AsyncLogger logger({.level = LogLevel::Info, .json = json, .queue_capacity = 1},
                               [&output](std::string_view line) { output.assign(line); });
            EXPECT_TRUE(
                logger.logAccess({.request_id = "one", .method = "GET", .target = "/api/"}));
        }
        EXPECT_NE(output.find("outcome"), std::string::npos);
        EXPECT_EQ(output.find("cache"), std::string::npos) << output;
    }
}

TEST(MetricsRegistryTest, PreservesInclusiveBucketsAndEscapesLabels) {
    MetricsRegistry metrics;
    for (int us : {1000, 5000, 25000, 100000, 1000000, 1000001}) {
        metrics.recordProxy(std::chrono::microseconds(us));
    }
    metrics.recordHttp("GET", 200, "a\"b\\c\nd", {});
    const auto text = metrics.renderPrometheus();
    int cumulative = 0;
    for (const auto* limit : {"0.001", "0.005", "0.025", "0.1", "1", "+Inf"}) {
        EXPECT_NE(text.find(std::string("pulsegate_proxy_duration_seconds_bucket{le=\"") + limit +
                            "\"} " + std::to_string(++cumulative) + "\n"),
                  std::string::npos);
    }
    EXPECT_NE(text.find(R"(route="a\"b\\c\nd")"), std::string::npos);
}

TEST(MetricsRegistryTest, ConcurrentScrapesKeepOneCircuitStateActive) {
    MetricsRegistry metrics;
    metrics.setCircuitState("api", "closed");
    std::latch start(2);
    auto writer = std::async(std::launch::async, [&] {
        start.arrive_and_wait();
        for (int i = 0; i < 500; ++i) {
            metrics.setCircuitState("api", i % 2 == 0 ? "closed" : "open");
            metrics.recordHttp("GET", 200, "api", {});
        }
    });
    start.arrive_and_wait();
    for (int i = 0; i < 30; ++i) {
        const auto text = metrics.renderPrometheus();
        const bool open =
            text.find("pulsegate_circuit_state{state=\"open\",upstream=\"api\"} 1\n") !=
            std::string::npos;
        const bool closed =
            text.find("pulsegate_circuit_state{state=\"closed\",upstream=\"api\"} 1\n") !=
            std::string::npos;
        EXPECT_NE(open, closed);
    }
    writer.get();
    EXPECT_NE(metrics.renderPrometheus().find("pulsegate_http_requests_total{method=\"GET\",route="
                                              "\"api\",status_class=\"2xx\"} 500\n"),
              std::string::npos);
}

TEST(MetricsRegistryTest, RendersLowCardinalityCountersHistogramsAndGauges) {
    MetricsRegistry metrics;
    metrics.connectionAccepted();
    metrics.recordHttp("GET", 200, "healthz", std::chrono::microseconds(800));
    metrics.recordHttp("GET", 404, "unmatched", std::chrono::milliseconds(2));
    metrics.connectionRejected("resource_limit");
    metrics.recordUpstream("catalog", "success");
    metrics.recordConnect("catalog", "success", std::chrono::milliseconds(4));
    metrics.recordRateLimit("route", "api", false, true);
    metrics.setCircuitState("catalog", "open");
    metrics.setRuntimeActiveCoroutines(3);
    metrics.setOutputBufferBytes(128);
    metrics.recordLogDrop();

    const auto rendered = metrics.renderPrometheus();
    EXPECT_NE(rendered.find("pulsegate_http_requests_total{method=\"GET\",route=\"healthz\",status_"
                            "class=\"2xx\"} 1"),
              std::string::npos);
    EXPECT_NE(rendered.find("pulsegate_http_request_duration_seconds_bucket{method=\"GET\",route="
                            "\"healthz\",status_class=\"2xx\",le=\"0.001\"} 1"),
              std::string::npos);
    EXPECT_NE(rendered.find("pulsegate_rejected_connections_total{reason=\"resource_limit\"} 1"),
              std::string::npos);
    EXPECT_NE(rendered.find(
                  "pulsegate_upstream_requests_total{result=\"success\",upstream=\"catalog\"} 1"),
              std::string::npos);
    EXPECT_EQ(rendered.find("pulsegate_cache_"), std::string::npos);
    EXPECT_NE(rendered.find("pulsegate_rate_limit_rejections_total{route=\"api\"} 1"),
              std::string::npos);
    EXPECT_NE(rendered.find("pulsegate_circuit_state{state=\"open\",upstream=\"catalog\"} 1"),
              std::string::npos);
    EXPECT_NE(
        rendered.find(
            "pulsegate_rate_limit_requests_total{outcome=\"key_capacity\",scope=\"route\"} 1\n"),
        std::string::npos);
    EXPECT_NE(rendered.find(
                  "pulsegate_rate_limit_requests_total{outcome=\"rejected\",scope=\"route\"} 1\n"),
              std::string::npos);
    EXPECT_NE(rendered.find("pulsegate_active_connections 1"), std::string::npos);
    EXPECT_NE(rendered.find("pulsegate_logs_dropped_total 1"), std::string::npos);
}

}  // namespace
}  // namespace pulsegate::http
