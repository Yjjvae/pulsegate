#include "pulsegate/net/listener.h"

#include <gtest/gtest.h>

#include <array>
#include <boost/asio/ip/address_v4.hpp>
#include <boost/system/system_error.hpp>
#include <chrono>
#include <exception>
#include <future>
#include <stdexcept>
#include <string>
#include <thread>

#include "pulsegate/net/detail/accepted_socket_options.h"
#include "pulsegate/runtime/asio_runtime.h"

namespace {

namespace asio = pulsegate::net::asio;
using pulsegate::net::ErrorCode;
using pulsegate::net::Listener;
using pulsegate::net::tcp;
using pulsegate::net::detail::enableAcceptedSocketNoDelay;
using pulsegate::runtime::AsioRuntime;
using namespace std::chrono_literals;

struct NoDelaySnapshot {
    ErrorCode error;
    bool enabled{false};
};

NoDelaySnapshot socketNoDelay(tcp::socket& socket) {
    tcp::no_delay option;
    ErrorCode error;
    socket.get_option(option, error);
    return {.error = error, .enabled = !error && option.value()};
}

TEST(ListenerSocketOptionsTest, ReportsFirstOptionFailureAndPreservesSocket) {
    asio::io_context context;
    tcp::socket closed(context);
    bool reported = false;
    int reports = 0;
    std::string operation;
    ErrorCode observed;
    const auto on_error = [&](std::string_view name, std::exception_ptr failure) {
        ++reports;
        operation = name;
        try {
            std::rethrow_exception(failure);
        } catch (const boost::system::system_error& error) {
            observed = error.code();
        }
    };

    // Asio returns a real socket error for this deliberately closed socket.
    // No production injection or forced process failure is needed.
    EXPECT_NO_THROW(enableAcceptedSocketNoDelay(closed, reported, on_error));
    EXPECT_NO_THROW(enableAcceptedSocketNoDelay(closed, reported, on_error));
    EXPECT_TRUE(reported);
    EXPECT_EQ(reports, 1);
    EXPECT_EQ(operation, "listener.set_tcp_nodelay");
    EXPECT_TRUE(observed);
    EXPECT_FALSE(closed.is_open());

    // A previous warning suppresses only repeated reporting, not subsequent
    // attempts to configure a socket.
    tcp::socket next(context, tcp::v4());
    enableAcceptedSocketNoDelay(next, reported, on_error);
    const auto option = socketNoDelay(next);
    EXPECT_FALSE(option.error);
    EXPECT_TRUE(option.enabled);
    EXPECT_TRUE(next.is_open());
    EXPECT_EQ(reports, 1);
}

TEST(ListenerSocketOptionsTest, OptionFailureWithThrowingErrorSinkDoesNotEscape) {
    asio::io_context context;
    tcp::socket closed(context);
    bool reported = false;
    int reports = 0;
    const auto on_error = [&](std::string_view, std::exception_ptr) {
        ++reports;
        throw std::runtime_error("diagnostic callback failure");
    };

    // Optional socket configuration and its notification cannot take the
    // listener down or change ownership of the socket.
    EXPECT_NO_THROW(enableAcceptedSocketNoDelay(closed, reported, on_error));
    EXPECT_NO_THROW(enableAcceptedSocketNoDelay(closed, reported, on_error));
    EXPECT_TRUE(reported);
    EXPECT_EQ(reports, 1);
    EXPECT_FALSE(closed.is_open());

    tcp::socket next(context, tcp::v4());
    enableAcceptedSocketNoDelay(next, reported, on_error);
    const auto option = socketNoDelay(next);
    EXPECT_FALSE(option.error);
    EXPECT_TRUE(option.enabled);
    EXPECT_EQ(reports, 1);
}

TEST(ListenerTest, AcceptedSocketsHaveTcpNoDelayBeforeSessionFactoryWithMultipleWorkers) {
    constexpr std::size_t kConnections = 4;
    AsioRuntime runtime(4);
    std::array<NoDelaySnapshot, kConnections> observations{};
    std::size_t accepted = 0;
    std::size_t reports = 0;
    std::promise<void> all_accepted;
    auto completed = all_accepted.get_future();
    const auto listener = std::make_shared<Listener>(
        runtime.context(), tcp::endpoint(asio::ip::address_v4::loopback(), 0), 16,
        [&](tcp::socket socket) {
            const auto option = socketNoDelay(socket);
            if (accepted < observations.size()) {
                observations[accepted] = option;
            }
            if (++accepted == observations.size()) {
                all_accepted.set_value();
            }
        },
        [&](std::string_view, std::exception_ptr) { ++reports; });
    const auto endpoint = listener->localEndpoint();
    listener->start();
    runtime.start();

    asio::io_context client_context;
    ErrorCode connect_error;
    for (std::size_t i = 0; i < kConnections; ++i) {
        tcp::socket client(client_context);
        client.connect(endpoint, connect_error);
        if (connect_error) {
            break;
        }
    }
    const auto status = completed.wait_for(3s);

    // Cleanup before assertions even when connection or notification failed.
    listener->stop();
    runtime.requestStop();
    runtime.join();

    ASSERT_FALSE(connect_error);
    ASSERT_EQ(status, std::future_status::ready);
    EXPECT_EQ(accepted, kConnections);
    EXPECT_EQ(reports, 0U);
    for (const auto& observed : observations) {
        EXPECT_FALSE(observed.error);
        EXPECT_TRUE(observed.enabled);
    }
}

TEST(ListenerTest, FactoryExceptionDoesNotPreventNextAcceptAndStopDrainsPendingAccept) {
    asio::io_context context(1);
    std::size_t accepted = 0;
    std::size_t reports = 0;
    std::string operation;
    std::array<NoDelaySnapshot, 2> observations{};
    std::promise<void> second_accepted;
    auto next = second_accepted.get_future();
    const auto listener = std::make_shared<Listener>(
        context, tcp::endpoint(asio::ip::address_v4::loopback(), 0), 16,
        [&](tcp::socket socket) {
            if (accepted < observations.size()) {
                observations[accepted] = socketNoDelay(socket);
            }
            if (++accepted == 1) {
                throw std::runtime_error("synthetic session factory failure");
            }
            if (accepted == 2) {
                second_accepted.set_value();
            }
        },
        [&](std::string_view name, std::exception_ptr) {
            ++reports;
            operation = name;
        });
    const auto endpoint = listener->localEndpoint();
    std::promise<std::exception_ptr> worker_finished;
    auto finished = worker_finished.get_future();
    listener->start();
    std::jthread worker([&] {
        try {
            context.run();
            worker_finished.set_value(nullptr);
        } catch (...) {
            worker_finished.set_value(std::current_exception());
        }
    });

    asio::io_context client_context;
    ErrorCode first_error;
    ErrorCode second_error;
    {
        tcp::socket first(client_context);
        first.connect(endpoint, first_error);
        tcp::socket second(client_context);
        if (!first_error) {
            second.connect(endpoint, second_error);
        }
    }
    const auto accepted_status = next.wait_for(3s);
    listener->stop();
    // With no work guard, closing the acceptor must unblock context.run()
    // naturally; force-stop only as a deterministic test cleanup if it does not.
    const auto finished_status = finished.wait_for(3s);
    if (finished_status != std::future_status::ready) {
        context.stop();
    }
    worker.join();

    ASSERT_FALSE(first_error);
    ASSERT_FALSE(second_error);
    ASSERT_EQ(accepted_status, std::future_status::ready);
    ASSERT_EQ(finished_status, std::future_status::ready);
    EXPECT_FALSE(finished.get());
    EXPECT_EQ(accepted, 2U);
    EXPECT_EQ(reports, 1U);
    EXPECT_EQ(operation, "listener.session_factory");
    for (const auto& observed : observations) {
        EXPECT_FALSE(observed.error);
        EXPECT_TRUE(observed.enabled);
    }
}

}  // namespace
