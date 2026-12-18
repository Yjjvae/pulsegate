#include <gtest/gtest.h>
#include <netdb.h>

#include <atomic>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/io_context.hpp>
#include <chrono>
#include <string_view>

#include "pulsegate/http/health_checker.h"

namespace {
std::atomic<bool> entered{false};
std::atomic<bool> released{false};
constexpr auto host = "blocked.invalid";
}  // namespace

extern "C" int __real_getaddrinfo(const char*, const char*, const addrinfo*, addrinfo**);
extern "C" int __wrap_getaddrinfo(const char* name, const char* service, const addrinfo* hints,
                                  addrinfo** result) {
    if (name && std::string_view(name) == host) {
        entered.store(true);
        released.wait(false);
        // A successful result delivered after timeout must not start a connection.
        name = "127.0.0.1";
    }
    return __real_getaddrinfo(name, service, hints, result);
}

namespace pulsegate::http {
namespace {
using namespace std::chrono_literals;

class DnsDeadlineTest : public ::testing::Test {
   protected:
    void SetUp() override {
        context.executor = net::asio::make_strand(io);
        context.write_downstream = [](std::string) -> net::Awaitable<bool> { co_return true; };
        entered = false;
        released = false;
    }
    void drain() {
        released = true;
        released.notify_all();
        io.restart();
        io.run();
    }
    template <class Predicate>
    void runUntil(Predicate done) {
        const auto limit = std::chrono::steady_clock::now() + 1s;
        while (!done() && std::chrono::steady_clock::now() < limit) {
            if (!io.run_one_for(10ms) && io.stopped()) break;
        }
    }
    net::asio::io_context io;
    RequestContext context{};
    const UpstreamEndpoint endpoint{host, "9000"};
    const std::string id = std::string(host) + ":9000";
};

TEST_F(DnsDeadlineTest, TimeoutReleasesOnlyLeaseBeforeResolverReturns) {
    ProxyLimits limits;
    limits.dns_timeout = 100ms;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    limits.pool_limits.max_waiters = 0;
    ReverseProxy proxy({endpoint}, limits);
    std::vector<int> statuses;
    for (std::size_t i = 1; i <= 2; ++i) {
        net::asio::co_spawn(context.executor, proxy(context, HttpRequest{}),
                            [&](std::exception_ptr error, HttpResponse response) {
                                EXPECT_FALSE(error);
                                statuses.push_back(response.status_code);
                            });
        runUntil([&] { return statuses.size() == i; });
        if (statuses.size() != i) break;
    }
    EXPECT_TRUE(entered);
    EXPECT_EQ(statuses, (std::vector<int>{504, 504}));
    proxy.stop();
    drain();
    EXPECT_EQ(statuses, (std::vector<int>{504, 504}));
    EXPECT_EQ(proxy.health()->snapshot()->endpoints.at(id).consecutive_failures, 2U);
}

TEST_F(DnsDeadlineTest, TotalDeadlineWinsWhileDnsDeadlineIsStillPending) {
    ProxyLimits limits;
    limits.total_timeout = 100ms;
    limits.dns_timeout = 1min;
    auto session = std::make_shared<ProxySession>(context.executor, endpoint, limits);
    std::vector<ProxyError> outcomes;
    net::asio::co_spawn(context.executor, session->forward(context, HttpRequest{}),
                        [&](std::exception_ptr error, ProxyResult result) {
                            EXPECT_FALSE(error);
                            outcomes.push_back(result.error);
                        });
    runUntil([&] { return !outcomes.empty(); });
    EXPECT_TRUE(entered);
    EXPECT_EQ(session->stopReason(), ProxyStopReason::TotalTimeout);
    EXPECT_EQ(outcomes, (std::vector{ProxyError::ResponseTimeout}));
    drain();
    EXPECT_EQ(outcomes, (std::vector{ProxyError::ResponseTimeout}));
}

TEST_F(DnsDeadlineTest, ShutdownCancelsLookupWithoutPenalizingUpstream) {
    ProxyLimits limits;
    limits.total_timeout = limits.dns_timeout = 1min;
    ReverseProxy proxy({endpoint}, limits);
    std::weak_ptr<ProxySession> session;
    context.set_current_proxy = [&](auto current) { session = current; };
    int completions = 0;
    net::asio::co_spawn(context.executor, proxy(context, HttpRequest{}),
                        [&](std::exception_ptr error, HttpResponse response) {
                            EXPECT_FALSE(error);
                            EXPECT_EQ(response.status_code, 503);
                            ++completions;
                        });
    runUntil([] { return entered.load(); });
    EXPECT_TRUE(entered);
    if (auto current = session.lock()) current->cancel(ProxyStopReason::ServerShutdown);
    runUntil([&] { return completions != 0; });
    EXPECT_EQ(completions, 1);
    EXPECT_EQ(context.proxy_outcome, "downstream_cancelled");
    proxy.stop();
    drain();
    EXPECT_EQ(completions, 1);
    EXPECT_EQ(proxy.health()->snapshot()->endpoints.at(id).consecutive_failures, 0U);
}

TEST_F(DnsDeadlineTest, StoppedCheckerReleasesProbeWithoutPublishingFailure) {
    auto health = std::make_shared<HealthStateStore>();
    health->addEndpoint(id);
    auto checker = std::make_shared<HealthChecker>(
        io.get_executor(), HealthCheckConfig{.interval = 1min, .timeout = 1min},
        std::vector<UpstreamEndpoint>{endpoint}, health);
    std::weak_ptr<HealthChecker> weak = checker;
    checker->start();
    runUntil([] { return entered.load(); });
    EXPECT_TRUE(entered);
    checker->stop();
    checker.reset();
    runUntil([&] { return weak.expired(); });
    EXPECT_TRUE(weak.expired());
    drain();
    EXPECT_EQ(health->snapshot()->endpoints.at(id).consecutive_failures, 0U);
}

TEST_F(DnsDeadlineTest, ProbePublishesOneFailureWhileLookupIsBlocked) {
    auto health = std::make_shared<HealthStateStore>(HealthThresholds{.unhealthy_threshold = 1});
    health->addEndpoint(id);
    auto checker = std::make_shared<HealthChecker>(
        io.get_executor(), HealthCheckConfig{.interval = 1min, .timeout = 100ms},
        std::vector<UpstreamEndpoint>{endpoint}, health);
    checker->start();
    runUntil([&] { return !health->isHealthy(id); });
    EXPECT_TRUE(entered);
    EXPECT_FALSE(health->isHealthy(id));
    checker->stop();
    drain();
    EXPECT_EQ(health->snapshot()->endpoints.at(id).consecutive_failures, 1U);
}
}  // namespace
}  // namespace pulsegate::http
