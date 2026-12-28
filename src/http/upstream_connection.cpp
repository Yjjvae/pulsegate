#include "pulsegate/http/upstream_connection.h"

#include <boost/asio/co_spawn.hpp>
#include <boost/asio/connect.hpp>
#include <boost/asio/dispatch.hpp>
#include <boost/asio/write.hpp>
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

net::Awaitable<net::ErrorCode> UpstreamConnection::write(net::asio::const_buffer bytes) {
    return net::asio::co_spawn(strand_, writeOnOwner(shared_from_this(), bytes),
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

net::Awaitable<net::ErrorCode> UpstreamConnection::writeOnOwner(
    std::shared_ptr<UpstreamConnection> self, net::asio::const_buffer bytes) {
    if (self->cancelled_) co_return net::asio::error::operation_aborted;
    net::ErrorCode error;
    co_await net::asio::async_write(self->socket_, bytes,
                                    net::asio::redirect_error(net::use_awaitable, error));
    if (self->cancelled_) co_return net::asio::error::operation_aborted;
    co_return error;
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
