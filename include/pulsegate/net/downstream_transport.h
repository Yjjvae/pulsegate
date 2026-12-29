#pragma once

#include <boost/asio/buffer.hpp>
#include <chrono>
#include <memory>
#include <string>

#include "pulsegate/net/asio_types.h"

namespace pulsegate::net {

struct DownstreamTlsConfig {
    std::string certificate_chain_file;
    std::string private_key_file;
    std::chrono::milliseconds handshake_timeout{std::chrono::seconds(5)};
    bool operator==(const DownstreamTlsConfig&) const = default;
};

class DownstreamTlsContext;
// Reads local PEM files before binding a listener, never on an I/O worker.
std::shared_ptr<DownstreamTlsContext> loadDownstreamTls(const DownstreamTlsConfig& config);

// The socket always owns the original session strand. The optional TLS stream
// borrows this socket; neither may move while any async operation is in flight.
class DownstreamTransport {
   public:
    DownstreamTransport(tcp::socket socket, std::shared_ptr<DownstreamTlsContext> tls);
    ~DownstreamTransport();
    DownstreamTransport(const DownstreamTransport&) = delete;
    DownstreamTransport& operator=(const DownstreamTransport&) = delete;

    tcp::socket& socket() noexcept {
        return socket_;
    }
    bool usesTls() const noexcept {
        return static_cast<bool>(context_);
    }
    std::chrono::milliseconds handshakeTimeout() const noexcept;

    // Called once and only after registry admission. TLS I/O is sequential.
    Awaitable<void> handshake(ErrorCode& error);
    Awaitable<std::size_t> readSome(asio::mutable_buffer buffer, ErrorCode& error);
    Awaitable<std::size_t> writeAll(asio::const_buffer buffer, ErrorCode& error);
    Awaitable<void> shutdownTls(ErrorCode& error);

   private:
    struct TlsStream;
    tcp::socket socket_;
    std::shared_ptr<DownstreamTlsContext> context_;
    std::unique_ptr<TlsStream> tls_;
};

}  // namespace pulsegate::net
