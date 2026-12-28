#include <gtest/gtest.h>
#include <netdb.h>

#include <atomic>
#include <boost/asio/buffer.hpp>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/dispatch.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/ip/address_v4.hpp>
#include <boost/asio/read_until.hpp>
#include <boost/asio/write.hpp>
#include <chrono>
#include <exception>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "pulsegate/http/health_checker.h"
#include "pulsegate/runtime/scope_exit.h"

namespace {
std::atomic<bool> entered{false};
std::atomic<bool> released{false};
constexpr auto host = "blocked.invalid";
constexpr auto healthy_host = "healthy.invalid";
std::atomic<unsigned> healthy_lookups{0};
std::atomic<unsigned> blocked_lookups{0};
}  // namespace

extern "C" int __real_getaddrinfo(const char*, const char*, const addrinfo*, addrinfo**);
extern "C" int __wrap_getaddrinfo(const char* name, const char* service, const addrinfo* hints,
                                  addrinfo** result) {
    if (name && std::string_view(name) == host) {
        ++blocked_lookups;
        entered.store(true);
        released.wait(false);
        // A successful result delivered after timeout must not start a connection.
        name = "127.0.0.1";
    } else if (name && std::string_view(name) == healthy_host) {
        ++healthy_lookups;
        // B is predictably resolvable without external DNS. Count when the
        // underlying worker actually enters this lookup, not just submission.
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
        context.write_downstream = [](DownstreamFrame) -> net::Awaitable<bool> { co_return true; };
        entered = false;
        released = false;
        healthy_lookups = 0;
        blocked_lookups = 0;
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
    ReverseProxy proxy(io.get_executor(), {endpoint}, limits);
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

// A blocked OS lookup on one endpoint must not prevent the one existing
// safe GET failover from resolving and reaching a healthy endpoint.
TEST_F(DnsDeadlineTest, FailoverBlockedDnsReachesHealthyEndpoint) {
    // Listen only on local loopback. A positive GET control against B proves
    // both its deterministic DNS mapping and real HTTP response before fault.
    net::tcp::acceptor acceptor(io, net::tcp::endpoint{net::asio::ip::address_v4::loopback(), 0});
    net::tcp::socket server(io);
    const auto service = std::to_string(acceptor.local_endpoint().port());
    const UpstreamEndpoint a{host, service};
    const UpstreamEndpoint b{healthy_host, service};
    unsigned accepted = 0;
    unsigned responded = 0;
    std::exception_ptr server_error;
    auto serve = [&]() -> net::Awaitable<void> {
        while (acceptor.is_open()) {
            net::ErrorCode error;
            co_await acceptor.async_accept(server,
                                           net::asio::redirect_error(net::use_awaitable, error));
            if (error) co_return;
            ++accepted;
            std::string request;
            co_await net::asio::async_read_until(
                server, net::asio::dynamic_buffer(request, 4096), "\r\n\r\n",
                net::asio::redirect_error(net::use_awaitable, error));
            if (!error) {
                constexpr std::string_view reply =
                    "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK";
                co_await net::asio::async_write(
                    server, net::asio::buffer(reply.data(), reply.size()),
                    net::asio::redirect_error(net::use_awaitable, error));
                if (!error) ++responded;
            }
            net::ErrorCode ignored;
            server.close(ignored);
        }
    };

    // Identical shortened, test-only phase/total budgets in both arms.
    ProxyLimits limits;
    limits.dns_timeout = 200ms;
    limits.total_timeout = 2s;
    ReverseProxy control(io.get_executor(), {b}, limits);
    // A cold, independent pool forces the second transaction to resolve B
    // anew rather than reuse the control connection. Production is unchanged.
    ReverseProxy fault(io.get_executor(), {a, b}, limits);
    std::weak_ptr<ProxySession> current;
    std::string current_endpoint;
    std::vector<std::pair<std::string, ProxyStopReason>> attempts;
    bool record_attempts = false;
    context.set_current_proxy = [&](std::weak_ptr<ProxySession> next) {
        if (next.lock()) {
            current = std::move(next);
            current_endpoint = context.upstream;
        } else {
            // tryEndpoint clears the hook after forwardUntil returns, while
            // the actual session is still alive. This is the exact stop reason,
            // not inferred from response duration or the final timeout label.
            if (auto session = current.lock(); record_attempts && session) {
                attempts.emplace_back(current_endpoint, session->stopReason());
            }
            current.reset();
        }
    };

    std::optional<HttpResponse> control_response;
    std::optional<HttpResponse> fault_response;
    std::exception_ptr control_error;
    std::exception_ptr fault_error;
    bool control_done = false;
    bool fault_done = false;
    // Release the OS resolver latch even after any fatal assertion. Close
    // test-owned sockets, stop both pools and settle handlers before captured
    // state is destroyed. No arbitrary sleep or external DNS/network.
    const auto cleanup = runtime::makeScopeExit([&] {
        if (auto session = current.lock()) session->cancel(ProxyStopReason::ServerShutdown);
        control.stop();
        fault.stop();
        net::ErrorCode ignored;
        acceptor.close(ignored);
        server.close(ignored);
        drain();
    });
    net::asio::co_spawn(context.executor, serve(),
                        [&](std::exception_ptr error) { server_error = error; });

    HttpRequest get;
    get.method = HttpMethod::Get;
    get.target = "/proxy/item";
    net::asio::co_spawn(context.executor, control(context, get),
                        [&](std::exception_ptr error, HttpResponse response) {
                            control_error = error;
                            control_response.emplace(std::move(response));
                            control_done = true;
                        });
    runUntil([&] { return control_done && (control_error || responded == 1); });
    ASSERT_TRUE(control_done);
    ASSERT_FALSE(control_error);
    ASSERT_TRUE(control_response.has_value());
    ASSERT_EQ(control_response->status_code, 200);
    ASSERT_TRUE(control_response->already_written);
    ASSERT_EQ(context.proxy_outcome, "complete");
    ASSERT_FALSE(server_error);
    ASSERT_EQ(accepted, 1U);
    ASSERT_EQ(responded, 1U);
    ASSERT_EQ(healthy_lookups.load(), 1U);
    ASSERT_FALSE(entered.load());
    ASSERT_TRUE(current.expired());
    ASSERT_TRUE(fault.health()->isHealthy(b.host + ":" + b.service));

    record_attempts = true;
    const auto fault_started = std::chrono::steady_clock::now();
    net::asio::co_spawn(context.executor, fault(context, get),
                        [&](std::exception_ptr error, HttpResponse response) {
                            fault_error = error;
                            fault_response.emplace(std::move(response));
                            fault_done = true;
                        });
    // Fault is held by an explicit latch, not inferred from time spent.
    // If the wrapper never actually starts A, the setup is not proved.
    runUntil([] { return entered.load(); });
    ASSERT_TRUE(entered.load());
    runUntil([&] { return fault_done && (fault_error || responded == 2); });
    ASSERT_TRUE(fault_done);
    ASSERT_FALSE(fault_error);
    ASSERT_TRUE(fault_response.has_value());
    EXPECT_FALSE(released.load());
    const std::vector<std::pair<std::string, ProxyStopReason>> expected{
        {a.host + ":" + a.service, ProxyStopReason::DnsTimeout},
        {b.host + ":" + b.service, ProxyStopReason::None}};
    EXPECT_EQ(attempts, expected);
    EXPECT_EQ(fault_response->status_code, 200);
    EXPECT_TRUE(fault_response->already_written);
    EXPECT_EQ(context.proxy_outcome, "complete");
    // B resolved and served a new full response before A's OS call returned.
    EXPECT_EQ(blocked_lookups.load(), 1U);
    EXPECT_EQ(healthy_lookups.load(), 2U);
    EXPECT_EQ(accepted, 2U);
    EXPECT_EQ(responded, 2U);
    EXPECT_FALSE(server_error);
    EXPECT_LT(std::chrono::steady_clock::now() - fault_started, limits.total_timeout);
}

TEST_F(DnsDeadlineTest, SameHostnameCannotOccupyBothWorkersAndCancelDoesNotRevive) {
    // Separate context lifetime allows us to check counts after its resolver
    // workers have joined, not merely before a late OS result returns.
    unsigned cancelled = 0;
    unsigned healthy_completed = 0;
    unsigned shared_completed = 0;
    {
        net::asio::io_context local;
        auto ex = net::asio::make_strand(local);
        auto a1 = std::make_shared<net::ResolveOperation>(ex);
        auto a2 = std::make_shared<net::ResolveOperation>(ex);
        auto a_other_port = std::make_shared<net::ResolveOperation>(ex);
        auto b = std::make_shared<net::ResolveOperation>(ex);
        unsigned submitted = 0;
        std::exception_ptr error;
        auto startA = [&](std::shared_ptr<net::ResolveOperation> lookup, std::string service,
                          bool expect_cancelled) -> net::Awaitable<void> {
            ++submitted;
            net::ErrorCode ec;
            const auto results = co_await lookup->resolve(host, service, ec);
            if (expect_cancelled) {
                EXPECT_EQ(ec, net::asio::error::operation_aborted);
                EXPECT_TRUE(results.empty());
                ++cancelled;
            } else {
                EXPECT_FALSE(ec);
                EXPECT_FALSE(results.empty());
                if (!results.empty()) {
                    EXPECT_TRUE(results.begin()->endpoint().address().is_loopback());
                    EXPECT_EQ(results.begin()->endpoint().port(), 9000);
                }
                ++shared_completed;
            }
        };
        auto startB = [&]() -> net::Awaitable<void> {
            net::ErrorCode ec;
            const auto results = co_await b->resolve(healthy_host, "9000", ec);
            EXPECT_FALSE(ec);
            EXPECT_FALSE(results.empty());
            ++healthy_completed;
        };
        auto complete = [&](std::exception_ptr failure) {
            if (failure) error = failure;
        };
        auto runLocalUntil = [&](auto done) {
            const auto limit = std::chrono::steady_clock::now() + 1s;
            while (!done() && std::chrono::steady_clock::now() < limit) {
                if (!local.run_one_for(10ms) && local.stopped()) break;
            }
        };
        auto cancelAll = [&] {
            net::asio::dispatch(ex, [&] {
                a1->cancel();
                a2->cancel();
                a_other_port->cancel();
                b->cancel();
            });
        };
        const auto cleanup = runtime::makeScopeExit([&] {
            cancelAll();
            released = true;
            released.notify_all();
            local.restart();
            local.run();
        });

        net::asio::co_spawn(ex, startA(a1, "9000", true), complete);
        runLocalUntil([] { return entered.load(); });
        ASSERT_TRUE(entered.load());
        net::asio::co_spawn(ex, startA(a2, "9000", false), complete);
        net::asio::co_spawn(ex, startA(a_other_port, "9001", true), complete);
        runLocalUntil([&] { return submitted == 3; });
        ASSERT_EQ(submitted, 3U);
        net::asio::co_spawn(ex, startB(), complete);
        runLocalUntil([&] { return healthy_completed != 0 || error; });
        ASSERT_EQ(healthy_completed, 1U);
        ASSERT_FALSE(error);
        ASSERT_FALSE(released.load());
        EXPECT_EQ(blocked_lookups.load(), 1U);
        EXPECT_EQ(healthy_lookups.load(), 1U);
        EXPECT_EQ(cancelled, 0U);

        // Cancel one of the shared waiters and the queued different service
        // while A is still held; the other same-key waiter remains alive.
        net::asio::dispatch(ex, [&] {
            a1->cancel();
            a_other_port->cancel();
        });
        runLocalUntil([&] { return cancelled == 2 || error; });
        ASSERT_EQ(cancelled, 2U);
        ASSERT_FALSE(error);
        ASSERT_FALSE(released.load());
        EXPECT_EQ(shared_completed, 0U);

        released = true;
        released.notify_all();
        runLocalUntil([&] { return shared_completed != 0 || error; });
        ASSERT_EQ(shared_completed, 1U);
        ASSERT_FALSE(error);
    }
    EXPECT_EQ(cancelled, 2U);
    EXPECT_EQ(shared_completed, 1U);
    EXPECT_EQ(healthy_completed, 1U);
    // The surviving same-key waiter shared A's one actual result; canceled
    // waiters did not revive and the queued different service never ran.
    EXPECT_EQ(blocked_lookups.load(), 1U);
    EXPECT_EQ(healthy_lookups.load(), 1U);
}

TEST_F(DnsDeadlineTest, TotalDeadlineWinsWhileDnsDeadlineIsStillPending) {
    ProxyLimits limits;
    limits.total_timeout = 100ms;
    limits.dns_timeout = 1min;
    auto session =
        std::make_shared<ProxySession>(context.executor, io.get_executor(), endpoint, limits);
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
    ReverseProxy proxy(io.get_executor(), {endpoint}, limits);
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
