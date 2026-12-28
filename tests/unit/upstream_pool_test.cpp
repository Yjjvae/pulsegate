#include "pulsegate/http/upstream_pool.h"

#include <gtest/gtest.h>

#include <array>
#include <boost/asio/bind_executor.hpp>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/executor_work_guard.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <boost/asio/read.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/asio/use_future.hpp>
#include <boost/asio/write.hpp>
#include <future>
#include <stdexcept>
#include <string_view>
#include <thread>

#include "pulsegate/http/observability.h"

namespace pulsegate::http {
namespace {
namespace asio = boost::asio;

TEST(UpstreamPoolPolicyTest, ReusesReturnedConnectionExclusively) {
    UpstreamPoolPolicy pool({.max_connections = 2, .max_idle_connections = 2, .max_reuses = 3});
    auto first = pool.acquire();
    ASSERT_TRUE(first.valid());
    const auto id = first.connectionId();
    EXPECT_EQ(pool.busyCount(), 1U);
    pool.releaseReusable(std::move(first));
    EXPECT_EQ(pool.busyCount(), 0U);
    EXPECT_EQ(pool.idleCount(), 1U);

    auto second = pool.acquire();
    EXPECT_TRUE(second.valid());
    EXPECT_EQ(second.connectionId(), id);
    EXPECT_EQ(pool.busyCount(), 1U);
    EXPECT_EQ(pool.idleCount(), 0U);
}

TEST(UpstreamPoolPolicyTest, ShrinkPreservesBusyLeasesAndTrimsIdle) {
    UpstreamPoolPolicy pool({.max_connections = 4, .max_idle_connections = 4});
    auto first = pool.acquire();
    auto second = pool.acquire();
    auto third = pool.acquire();
    auto fourth = pool.acquire();
    const auto newest = fourth.connectionId();
    pool.releaseReusable(std::move(third));
    pool.releaseReusable(std::move(fourth));
    ASSERT_EQ(pool.idleCount(), 2U);
    pool.updateCapacity(3, 2);
    ASSERT_EQ(pool.idleCount(), 1U);
    auto reused = pool.acquire();
    EXPECT_EQ(reused.connectionId(), newest);
    pool.updateCapacity(1, 1);
    EXPECT_EQ(pool.busyCount(), 3U);
    EXPECT_FALSE(pool.acquire().valid());
    pool.releaseReusable(std::move(first));
    EXPECT_FALSE(pool.acquire().valid());
    pool.releaseReusable(std::move(second));
    EXPECT_FALSE(pool.acquire().valid());
    pool.releaseReusable(std::move(reused));
    ASSERT_EQ(pool.idleCount(), 1U);
    EXPECT_EQ(pool.acquire().connectionId(), newest);
    EXPECT_THROW(pool.updateCapacity(1, 2), std::invalid_argument);
    EXPECT_THROW(pool.updateCapacity(1, 0), std::invalid_argument);
}

TEST(UpstreamPoolTest, GrowingCapacityAcknowledgesAndWakesBothExistingWaiters) {
    asio::io_context context;
    auto obs = std::make_shared<Observability>();
    auto pool = std::make_shared<UpstreamPool>(
        context.get_executor(), PoolLimits{.max_connections = 1,
                                           .max_idle_connections = 1,
                                           .max_waiters = 2,
                                           .acquire_timeout = std::chrono::seconds(5)});
    std::vector<UpstreamLease> leases;
    std::string order;
    const auto acquire = [&](char name) {
        pool->asyncAcquireUntil(
            std::chrono::steady_clock::time_point::max(), obs,
            asio::bind_executor(context.get_executor(),
                                [&, name](net::ErrorCode error, UpstreamLease lease) {
                                    EXPECT_FALSE(error);
                                    if (lease.valid()) leases.push_back(std::move(lease));
                                    order += name;
                                }));
    };
    acquire('A');
    context.poll();
    acquire('B');
    acquire('C');
    context.poll();
    ASSERT_EQ(order, "A");
    EXPECT_NE(obs->renderPrometheus().find("pulsegate_upstream_pool_waiters 2\n"),
              std::string::npos);
    bool acknowledged = false;
    pool->updateCapacity(3, 2, [&] { acknowledged = true; });
    context.poll();
    EXPECT_TRUE(acknowledged);
    EXPECT_EQ(order, "ABC");
    EXPECT_EQ(leases.size(), 3U);
    EXPECT_NE(obs->renderPrometheus().find("pulsegate_upstream_pool_waiters 0\n"),
              std::string::npos);
    for (auto& lease : leases) pool->releaseReusable(std::move(lease));
    pool->stop();
    context.run();
}

TEST(UpstreamPoolTest, GrowingCapacityDoesNotReviveExpiredWaiter) {
    asio::io_context context;
    auto pool = std::make_shared<UpstreamPool>(
        context.get_executor(), PoolLimits{.max_connections = 1, .max_idle_connections = 1});
    UpstreamLease held;
    pool->asyncAcquire(
        asio::bind_executor(context.get_executor(), [&](net::ErrorCode error, UpstreamLease lease) {
            EXPECT_FALSE(error);
            held = std::move(lease);
        }));
    context.poll();
    ASSERT_TRUE(held.valid());
    std::size_t calls = 0;
    net::ErrorCode result;
    pool->asyncAcquireUntil(
        std::chrono::steady_clock::now() - std::chrono::milliseconds(1),
        asio::bind_executor(context.get_executor(), [&](net::ErrorCode error, UpstreamLease lease) {
            ++calls;
            result = error;
            EXPECT_FALSE(lease.valid());
        }));
    // Both operations are posted in order to the same strand before it runs.
    // Growth must check the expired timer even if its handler has not run.
    bool acknowledged = false;
    pool->updateCapacity(2, 2, [&] { acknowledged = true; });
    context.poll();
    EXPECT_EQ(calls, 1U);
    EXPECT_EQ(result, asio::error::timed_out);
    EXPECT_TRUE(acknowledged);
    pool->releaseReusable(std::move(held));
    pool->stop();
    context.run();
}

TEST(UpstreamPoolTest, StopBeforeCapacityUpdateNeverGrantsQueuedLease) {
    asio::io_context context;
    auto pool = std::make_shared<UpstreamPool>(
        context.get_executor(), PoolLimits{.max_connections = 1, .max_idle_connections = 1});
    UpstreamLease held;
    pool->asyncAcquire(
        asio::bind_executor(context.get_executor(), [&](net::ErrorCode error, UpstreamLease lease) {
            EXPECT_FALSE(error);
            held = std::move(lease);
        }));
    context.poll();
    ASSERT_TRUE(held.valid());
    std::size_t calls = 0;
    net::ErrorCode result;
    pool->asyncAcquire(
        asio::bind_executor(context.get_executor(), [&](net::ErrorCode error, UpstreamLease lease) {
            ++calls;
            result = error;
            EXPECT_FALSE(lease.valid());
        }));
    pool->stop();
    bool acknowledged = false;
    pool->updateCapacity(2, 2, [&] { acknowledged = true; });
    context.poll();
    EXPECT_EQ(calls, 1U);
    EXPECT_EQ(result, asio::error::operation_aborted);
    EXPECT_TRUE(acknowledged);
    pool->releaseReusable(std::move(held));
    context.restart();
    context.run();
}

TEST(UpstreamConnectionTest, StartsClosedAndRetainsItsEndpointIdentity) {
    boost::asio::io_context context;
    UpstreamConnection connection(context.get_executor(),
                                  UpstreamEndpoint{.host = "backend.local", .service = "8081"});
    EXPECT_EQ(connection.endpoint().host, "backend.local");
    EXPECT_EQ(connection.endpoint().service, "8081");
    EXPECT_FALSE(connection.isOpen());
}

TEST(UpstreamConnectionTest, DistinctConnectionsRunOnIndependentOwnerStrands) {
    asio::io_context context;
    auto guard = asio::make_work_guard(context);
    auto first = std::make_shared<UpstreamConnection>(
        context.get_executor(), UpstreamEndpoint{.host = "127.0.0.1", .service = "8081"});
    auto second = std::make_shared<UpstreamConnection>(
        context.get_executor(), UpstreamEndpoint{.host = "127.0.0.1", .service = "8081"});
    std::promise<void> first_entered;
    std::promise<void> second_entered;
    std::promise<void> release;
    auto release_future = release.get_future().share();
    auto first_future = first_entered.get_future();
    auto second_future = second_entered.get_future();
    asio::post(first->executor(), [&] {
        first_entered.set_value();
        release_future.wait();
    });
    std::jthread worker1([&] { context.run(); });
    std::jthread worker2([&] { context.run(); });
    EXPECT_EQ(first_future.wait_for(std::chrono::seconds(2)), std::future_status::ready);
    asio::post(second->executor(), [&] { second_entered.set_value(); });
    // No release of the first owner until the second has had a chance to run.
    EXPECT_EQ(second_future.wait_for(std::chrono::seconds(2)), std::future_status::ready);
    release.set_value();
    guard.reset();
    worker1.join();
    worker2.join();
}

TEST(UpstreamConnectionTest, SocketOperationsReturnToCallerStrandAndCancelCannotReopen) {
    asio::io_context context;
    const auto caller = asio::make_strand(context);
    net::tcp::acceptor acceptor(context,
                                net::tcp::endpoint(asio::ip::make_address("127.0.0.1"), 0));
    const auto port = std::to_string(acceptor.local_endpoint().port());
    net::tcp::resolver resolver(context);
    const auto endpoints = resolver.resolve("127.0.0.1", port);
    auto connection = std::make_shared<UpstreamConnection>(
        context.get_executor(), UpstreamEndpoint{.host = "127.0.0.1", .service = port});
    auto server = asio::co_spawn(
        context,
        [&]() -> net::Awaitable<void> {
            auto socket = co_await acceptor.async_accept(net::use_awaitable);
            std::array<char, 4> request{};
            co_await asio::async_read(socket, asio::buffer(request), net::use_awaitable);
            EXPECT_EQ(std::string_view(request.data(), request.size()), "PING");
            co_await asio::async_write(socket, asio::buffer("PONG", 4), net::use_awaitable);
            // Keep the peer open without more bytes; cancellation of the
            // caller's next read closes the transport.
            std::array<char, 1> extra{};
            net::ErrorCode closed;
            co_await socket.async_read_some(asio::buffer(extra),
                                            asio::redirect_error(net::use_awaitable, closed));
            EXPECT_TRUE(closed);
        },
        asio::use_future);
    auto client = asio::co_spawn(
        caller,
        [&]() -> net::Awaitable<void> {
            EXPECT_TRUE(caller.running_in_this_thread());
            const auto connected = co_await connection->connect(endpoints);
            EXPECT_TRUE(caller.running_in_this_thread());
            EXPECT_FALSE(connected);
            if (connected) co_return;
            EXPECT_TRUE(connection->isOpen());
            const auto sent = co_await connection->write(asio::buffer("PING", 4));
            EXPECT_TRUE(caller.running_in_this_thread());
            EXPECT_FALSE(sent.error);
            EXPECT_FALSE(sent.stale_before_send);
            if (sent.error || sent.stale_before_send) co_return;
            std::array<char, 4> response{};
            std::size_t size = 0;
            while (size < response.size()) {
                const auto [error, count] = co_await connection->read(
                    asio::buffer(response.data() + size, response.size() - size));
                EXPECT_TRUE(caller.running_in_this_thread());
                EXPECT_FALSE(error);
                if (error || count == 0) co_return;
                size += count;
            }
            EXPECT_EQ(std::string_view(response.data(), response.size()), "PONG");
            // This post cannot run on the caller strand until the current
            // coroutine has suspended and submitted the read to its owner.
            asio::post(caller, [connection] { connection->cancelAndClose(); });
            const auto [aborted, count] = co_await connection->read(asio::buffer(response));
            EXPECT_TRUE(caller.running_in_this_thread());
            EXPECT_EQ(aborted, asio::error::operation_aborted);
            EXPECT_EQ(count, 0U);
            // A close queued to the owner must prevent a later connect from
            // reopening that transport, even if the caller runs concurrently.
            const auto cancelled = co_await connection->connect(endpoints);
            EXPECT_TRUE(caller.running_in_this_thread());
            EXPECT_EQ(cancelled, asio::error::operation_aborted);
            EXPECT_FALSE(connection->isOpen());
            const auto cancelled_write = co_await connection->write(asio::buffer("PING", 4), true);
            EXPECT_EQ(cancelled_write.error, asio::error::operation_aborted);
            EXPECT_FALSE(cancelled_write.stale_before_send);
        },
        asio::use_future);
    std::jthread worker([&] { context.run_for(std::chrono::seconds(3)); });
    context.run_for(std::chrono::seconds(3));
    worker.join();
    ASSERT_EQ(client.wait_for(std::chrono::seconds(0)), std::future_status::ready);
    ASSERT_EQ(server.wait_for(std::chrono::seconds(0)), std::future_status::ready);
    EXPECT_NO_THROW(client.get());
    EXPECT_NO_THROW(server.get());
}

TEST(UpstreamPoolPolicyTest, EnforcesCapacityAndDiscardNeverReturnsIdle) {
    UpstreamPoolPolicy pool({.max_connections = 1, .max_idle_connections = 1, .max_reuses = 3});
    auto lease = pool.acquire();
    ASSERT_TRUE(lease.valid());
    EXPECT_FALSE(pool.acquire().valid());
    pool.discard(std::move(lease), DiscardReason::ProtocolError);
    EXPECT_EQ(pool.busyCount(), 0U);
    EXPECT_EQ(pool.idleCount(), 0U);
    EXPECT_TRUE(pool.acquire().valid());
}

TEST(UpstreamPoolPolicyTest, StopsReusingAfterConfiguredReuseLimit) {
    UpstreamPoolPolicy pool({.max_connections = 1, .max_idle_connections = 1, .max_reuses = 1});
    auto first = pool.acquire();
    ASSERT_TRUE(first.valid());
    const auto id = first.connectionId();
    pool.releaseReusable(std::move(first));
    EXPECT_EQ(pool.idleCount(), 0U);
    auto second = pool.acquire();
    EXPECT_TRUE(second.valid());
    EXPECT_NE(second.connectionId(), id);
}

TEST(UpstreamPoolPolicyTest, PrunesConnectionsThatExceedTheIdleTimeout) {
    UpstreamPoolPolicy pool({.max_connections = 1,
                             .max_idle_connections = 1,
                             .max_reuses = 3,
                             .idle_timeout = std::chrono::milliseconds(1)});
    auto lease = pool.acquire();
    ASSERT_TRUE(lease.valid());
    pool.releaseReusable(std::move(lease));
    ASSERT_EQ(pool.idleCount(), 1U);
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
    pool.pruneIdle();
    EXPECT_EQ(pool.idleCount(), 0U);
}

TEST(UpstreamPoolTest, AsyncAcquireReturnsLeaseAndReportsCapacityOnCallerExecutor) {
    boost::asio::io_context context;
    auto pool = std::make_shared<UpstreamPool>(
        context.get_executor(),
        PoolLimits{.max_connections = 1, .max_idle_connections = 1, .max_waiters = 0});
    auto future = boost::asio::co_spawn(
        context,
        [pool]() -> net::Awaitable<std::pair<net::ErrorCode, net::ErrorCode>> {
            net::ErrorCode first_error;
            auto first = co_await pool->asyncAcquire(
                net::asio::redirect_error(net::use_awaitable, first_error));
            net::ErrorCode second_error;
            [[maybe_unused]] auto second = co_await pool->asyncAcquire(
                net::asio::redirect_error(net::use_awaitable, second_error));
            pool->discard(std::move(first), DiscardReason::LeaseAbandoned);
            pool->stop();
            co_return std::pair{first_error, second_error};
        },
        boost::asio::use_future);
    context.run();
    const auto [first, second] = future.get();
    EXPECT_FALSE(first);
    EXPECT_EQ(second, boost::asio::error::no_buffer_space);
}

TEST(UpstreamPoolTest, ForgottenLeaseIsDiscardedRatherThanReused) {
    boost::asio::io_context context;
    auto pool = std::make_shared<UpstreamPool>(
        context.get_executor(), PoolLimits{.max_connections = 1, .max_idle_connections = 1});
    auto future = boost::asio::co_spawn(
        context,
        [pool]() -> net::Awaitable<std::pair<std::uint64_t, std::uint64_t>> {
            net::ErrorCode error;
            std::uint64_t first_id = 0;
            {
                auto first = co_await pool->asyncAcquire(
                    net::asio::redirect_error(net::use_awaitable, error));
                EXPECT_FALSE(error);
                first_id = first.connectionId();
            }
            // Let the destructor's discard post run before the next acquire.
            co_await net::asio::post(net::use_awaitable);
            auto second =
                co_await pool->asyncAcquire(net::asio::redirect_error(net::use_awaitable, error));
            EXPECT_FALSE(error);
            const auto second_id = second.connectionId();
            pool->discard(std::move(second), DiscardReason::LeaseAbandoned);
            pool->stop();
            co_return std::pair{first_id, second_id};
        },
        boost::asio::use_future);
    context.run();
    const auto [first, second] = future.get();
    EXPECT_NE(first, second);
}

TEST(UpstreamPoolTest, StopCompletesQueuedAcquireWithOperationAborted) {
    boost::asio::io_context context;
    auto pool = std::make_shared<UpstreamPool>(
        context.get_executor(), PoolLimits{.max_connections = 1,
                                           .max_idle_connections = 1,
                                           .acquire_timeout = std::chrono::seconds(5),
                                           .idle_timeout = std::chrono::seconds(5)});
    auto first_future = boost::asio::co_spawn(
        context,
        [pool]() -> net::Awaitable<UpstreamLease> {
            net::ErrorCode error;
            co_return co_await pool->asyncAcquire(
                net::asio::redirect_error(net::use_awaitable, error));
        },
        boost::asio::use_future);
    context.run_for(std::chrono::milliseconds(10));
    auto first = first_future.get();
    ASSERT_TRUE(first.valid());

    context.restart();
    auto waiter = boost::asio::co_spawn(
        context,
        [pool]() -> net::Awaitable<net::ErrorCode> {
            net::ErrorCode error;
            [[maybe_unused]] auto lease =
                co_await pool->asyncAcquire(net::asio::redirect_error(net::use_awaitable, error));
            co_return error;
        },
        boost::asio::use_future);
    auto stopper = boost::asio::co_spawn(
        context,
        [pool]() -> net::Awaitable<void> {
            net::asio::steady_timer timer(co_await net::asio::this_coro::executor);
            timer.expires_after(std::chrono::milliseconds(1));
            co_await timer.async_wait(net::use_awaitable);
            pool->stop();
        },
        boost::asio::use_future);
    context.run();
    stopper.get();
    EXPECT_EQ(waiter.get(), boost::asio::error::operation_aborted);
    first = {};
}

class SingleSlotPoolTest : public testing::Test {
   protected:
    void SetUp() override {
        acquire('A');
        context.poll();
        ASSERT_TRUE(held.valid());
        first_id = held.connectionId();
        acquire('B');
        acquire('C');
        // Drain all ready work, including both strand posts, without waiting for timers.
        context.poll();
        ASSERT_EQ(completed, "A");
        EXPECT_NE(obs->renderPrometheus().find("pulsegate_upstream_pool_waiters 2\n"),
                  std::string::npos);
    }

    void TearDown() override {
        const auto text = obs->renderPrometheus();
        EXPECT_NE(text.find("pulsegate_upstream_pool_waiters 0\n"), std::string::npos);
        EXPECT_NE(text.find("pulsegate_upstream_pool_wait_duration_seconds_count 2\n"),
                  std::string::npos);
    }

    void acquire(char name) {
        pool->asyncAcquireUntil(
            std::chrono::steady_clock::time_point::max(), obs,
            asio::bind_executor(context.get_executor(),
                                [this, name](net::ErrorCode error, UpstreamLease lease) {
                                    completed += name;
                                    errors.push_back(error);
                                    EXPECT_EQ(lease.valid(), !error);
                                    if (lease.valid()) {
                                        EXPECT_FALSE(held.valid());
                                        held = std::move(lease);
                                    }
                                }));
    }

    void checkFifo(bool reused) {
        context.poll();
        ASSERT_EQ(completed, "AB");
        ASSERT_TRUE(held.valid());
        EXPECT_EQ(held.connectionId() == first_id, reused);
        pool->releaseReusable(std::move(held));
        context.poll();
        ASSERT_EQ(completed, "ABC");
        ASSERT_TRUE(held.valid());
        pool->discard(std::move(held), DiscardReason::ProtocolError);
        acquire('D');
        context.poll();
        EXPECT_TRUE(held.valid());
        pool->releaseReusable(std::move(held));
        pool->stop();
        context.run();
        EXPECT_EQ(completed, "ABCD");
        for (const auto& error : errors) EXPECT_FALSE(error);
    }

    std::shared_ptr<Observability> obs = std::make_shared<Observability>();
    asio::io_context context;
    std::shared_ptr<UpstreamPool> pool = std::make_shared<UpstreamPool>(
        context.get_executor(), PoolLimits{.max_connections = 1,
                                           .max_idle_connections = 1,
                                           .max_waiters = 2,
                                           .acquire_timeout = std::chrono::milliseconds(250)});
    UpstreamLease held;
    std::uint64_t first_id{};
    std::string completed;
    std::vector<net::ErrorCode> errors;
};

TEST_F(SingleSlotPoolTest, ReturnServesWaitersInOrder) {
    pool->releaseReusable(std::move(held));
    checkFifo(true);
}

TEST_F(SingleSlotPoolTest, DiscardServesWaitersInOrder) {
    pool->discard(std::move(held), DiscardReason::ProtocolError);
    checkFifo(false);
}

TEST_F(SingleSlotPoolTest, AbandonServesWaitersInOrder) {
    { auto abandoned = std::move(held); }
    checkFifo(false);
}

TEST_F(SingleSlotPoolTest, StopBeforeReturnAbortsExistingAndNewWaitersOnce) {
    pool->stop();
    pool->releaseReusable(std::move(held));
    acquire('D');
    context.run();
    ASSERT_EQ(completed, "ABCD");
    for (std::size_t i = 1; i < errors.size(); ++i)
        EXPECT_EQ(errors[i], asio::error::operation_aborted);
}

TEST_F(SingleSlotPoolTest, ReturnBeforeStopGrantsOnlyFirstWaiter) {
    pool->releaseReusable(std::move(held));
    pool->stop();
    context.run();
    ASSERT_EQ(completed, "ABC");
    EXPECT_FALSE(errors[1]);
    EXPECT_EQ(errors[2], asio::error::operation_aborted);
    EXPECT_EQ(held.connectionId(), first_id);
    context.restart();
    pool->releaseReusable(std::move(held));
    context.run();
}

TEST_F(SingleSlotPoolTest, ExpiredWaitersCannotReceiveLateReturn) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (completed.size() < 3 && context.run_one_until(deadline) != 0) {
    }
    pool->releaseReusable(std::move(held));
    pool->stop();
    context.run();
    ASSERT_TRUE(completed == "ABC" || completed == "ACB") << completed;
    EXPECT_EQ(errors[1], asio::error::timed_out);
    EXPECT_EQ(errors[2], asio::error::timed_out);
}

}  // namespace
}  // namespace pulsegate::http
