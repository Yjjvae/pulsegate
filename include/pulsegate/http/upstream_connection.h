#pragma once

#include <atomic>
#include <boost/asio/io_context.hpp>
#include <boost/asio/strand.hpp>
#include <memory>
#include <utility>

#include "pulsegate/http/upstream_endpoint.h"
#include "pulsegate/net/asio_types.h"

namespace pulsegate::http {

// Owns all mutable transport objects for one reusable upstream TCP connection.
// Socket initiation, completion and cancellation all run on its own strand.
// The caller awaits a separate operation and resumes on its original executor.
class UpstreamConnection : public std::enable_shared_from_this<UpstreamConnection> {
   public:
    UpstreamConnection(net::asio::io_context::executor_type executor, UpstreamEndpoint endpoint);

    [[nodiscard]] const UpstreamEndpoint& endpoint() const noexcept;
    [[nodiscard]] net::asio::any_io_executor executor() const noexcept;
    [[nodiscard]] bool isOpen() const noexcept;
    net::Awaitable<net::ErrorCode> connect(net::tcp::resolver::results_type endpoints);
    // Callers keep buffers alive until the returned operation completes.
    net::Awaitable<net::ErrorCode> write(net::asio::const_buffer bytes);
    net::Awaitable<std::pair<net::ErrorCode, std::size_t>> read(net::asio::mutable_buffer bytes);
    void cancelAndClose();

   private:
    static net::Awaitable<net::ErrorCode> connectOnOwner(
        std::shared_ptr<UpstreamConnection> self, net::tcp::resolver::results_type endpoints);
    static net::Awaitable<net::ErrorCode> writeOnOwner(std::shared_ptr<UpstreamConnection> self,
                                                       net::asio::const_buffer bytes);
    static net::Awaitable<std::pair<net::ErrorCode, std::size_t>> readOnOwner(
        std::shared_ptr<UpstreamConnection> self, net::asio::mutable_buffer bytes);
    void cancelAndCloseInStrand();

    UpstreamEndpoint endpoint_;
    net::asio::strand<net::asio::any_io_executor> strand_;
    net::tcp::socket socket_;
    // Only the owner mutates the transport. Readers need a safe cached
    // connected flag, not a concurrent socket_.is_open() query.
    std::atomic<bool> open_{false};
    bool cancelled_{false};
};

}  // namespace pulsegate::http
