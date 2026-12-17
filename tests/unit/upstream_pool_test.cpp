#include "pulsegate/http/upstream_pool.h"

#include <gtest/gtest.h>

#include <boost/asio/bind_executor.hpp>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/asio/use_future.hpp>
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

TEST(UpstreamConnectionTest, StartsClosedAndRetainsItsEndpointIdentity) {
    boost::asio::io_context context;
    UpstreamConnection connection(context.get_executor(),
                                  UpstreamEndpoint{.host = "backend.local", .service = "8081"});
    EXPECT_EQ(connection.endpoint().host, "backend.local");
    EXPECT_EQ(connection.endpoint().service, "8081");
    EXPECT_FALSE(connection.isOpen());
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
