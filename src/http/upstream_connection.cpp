#include "pulsegate/http/upstream_connection.h"

#include <sys/socket.h>

#include <boost/asio/co_spawn.hpp>
#include <boost/asio/connect.hpp>
#include <boost/asio/dispatch.hpp>
#include <boost/asio/write.hpp>
#include <cerrno>
#include <utility>

namespace pulsegate::http {

UpstreamConnection::UpstreamConnection(net::asio::io_context::executor_type executor,
                                       UpstreamEndpoint endpoint)
    : endpoint_(std::move(endpoint)),
      strand_(net::asio::make_strand(std::move(executor))),
      socket_(strand_) {}

const UpstreamEndpoint& UpstreamConnection::endpoint() const noexcept {
    return endpoint_;
}

net::asio::any_io_executor UpstreamConnection::executor() const noexcept {
    return strand_;
}

bool UpstreamConnection::isOpen() const noexcept {
    return open_.load(std::memory_order_acquire);
}

net::Awaitable<net::ErrorCode> UpstreamConnection::connect(
    net::tcp::resolver::results_type endpoints) {
    return net::asio::co_spawn(strand_, connectOnOwner(shared_from_this(), std::move(endpoints)),
                               net::use_awaitable);
}

net::Awaitable<UpstreamConnection::WriteResult> UpstreamConnection::write(
    net::asio::const_buffer bytes, bool validate_idle) {
    return net::asio::co_spawn(strand_, writeOnOwner(shared_from_this(), bytes, validate_idle),
                               net::use_awaitable);
}

net::Awaitable<std::pair<net::ErrorCode, std::size_t>> UpstreamConnection::read(
    net::asio::mutable_buffer bytes) {
    return net::asio::co_spawn(strand_, readOnOwner(shared_from_this(), bytes), net::use_awaitable);
}

net::Awaitable<net::ErrorCode> UpstreamConnection::connectOnOwner(
    std::shared_ptr<UpstreamConnection> self, net::tcp::resolver::results_type endpoints) {
    if (self->cancelled_) co_return net::asio::error::operation_aborted;
    net::ErrorCode error;
    co_await net::asio::async_connect(self->socket_, endpoints,
                                      net::asio::redirect_error(net::use_awaitable, error));
    // A cancellation may close a successfully connected socket before
    // its completion resumes here. Never publish it as reusable, but keep
    // the actual async_connect result for the caller's TCP metric.
    self->open_.store(!error && !self->cancelled_, std::memory_order_release);
    co_return error;
}

net::Awaitable<UpstreamConnection::WriteResult> UpstreamConnection::writeOnOwner(
    std::shared_ptr<UpstreamConnection> self, net::asio::const_buffer bytes, bool validate_idle) {
    if (self->cancelled_) co_return WriteResult{net::asio::error::operation_aborted};
    if (validate_idle) {
        // On Linux a cached connected flag cannot reveal a peer FIN/RST.
        // A fully framed idle HTTP connection must have no readable data.
        // Peek without consuming bytes or changing the socket's blocking mode.
        // Both the probe and first write execute on the transport owner.
        if (!self->socket_.is_open()) {
            self->open_.store(false, std::memory_order_release);
            net::ErrorCode ignored;
            self->socket_.close(ignored);
            co_return WriteResult{.error = {}, .stale_before_send = true};
        }
        char peek;
        const auto count = ::recv(self->socket_.native_handle(), &peek, 1, MSG_PEEK | MSG_DONTWAIT);
        const auto code = count < 0 ? errno : 0;
        if (count >= 0 || code == ECONNRESET || code == ENOTCONN || code == ECONNABORTED ||
            code == EPIPE || code == EINTR) {
            // EOF, unexpected readable bytes, or a failed/interrupted
            // validation: retire conservatively before submitting a request.
            // Unlike cancellation, this permits one fresh TCP connect within
            // the same still-exclusive lease.
            self->open_.store(false, std::memory_order_release);
            net::ErrorCode ignored;
            self->socket_.close(ignored);
            co_return WriteResult{.error = {}, .stale_before_send = true};
        }
        if (code != EAGAIN && code != EWOULDBLOCK)
            co_return WriteResult{net::ErrorCode(code, boost::system::system_category())};
    }
    net::ErrorCode error;
    co_await net::asio::async_write(self->socket_, bytes,
                                    net::asio::redirect_error(net::use_awaitable, error));
    if (self->cancelled_) co_return WriteResult{net::asio::error::operation_aborted};
    co_return WriteResult{error};
}

net::Awaitable<std::pair<net::ErrorCode, std::size_t>> UpstreamConnection::readOnOwner(
    std::shared_ptr<UpstreamConnection> self, net::asio::mutable_buffer bytes) {
    if (self->cancelled_)
        co_return std::pair<net::ErrorCode, std::size_t>{net::asio::error::operation_aborted, 0};
    net::ErrorCode error;
    const auto count = co_await self->socket_.async_read_some(
        bytes, net::asio::redirect_error(net::use_awaitable, error));
    if (self->cancelled_) error = net::asio::error::operation_aborted;
    co_return std::pair{error, count};
}

void UpstreamConnection::cancelAndClose() {
    const auto self = shared_from_this();
    net::asio::dispatch(strand_, [self] { self->cancelAndCloseInStrand(); });
}

void UpstreamConnection::cancelAndCloseInStrand() {
    cancelled_ = true;
    open_.store(false, std::memory_order_release);
    net::ErrorCode ignored;
    socket_.cancel(ignored);
    socket_.close(ignored);
}

}  // namespace pulsegate::http
