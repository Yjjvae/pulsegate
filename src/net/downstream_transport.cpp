#include "pulsegate/net/downstream_transport.h"

#include <openssl/ssl.h>
#include <openssl/x509.h>

#include <boost/asio/ssl.hpp>
#include <boost/asio/write.hpp>
#include <stdexcept>
#include <utility>

namespace pulsegate::net {
namespace ssl = asio::ssl;

namespace {
int selectHttp11(SSL*, const unsigned char** out, unsigned char* out_len,
                 const unsigned char* offered, unsigned int length, void*) noexcept {
    static constexpr unsigned char supported[] = {8, 'h', 't', 't', 'p', '/', '1', '.', '1'};
    unsigned char* selected = nullptr;
    if (SSL_select_next_proto(&selected, out_len, supported, sizeof(supported), offered, length) !=
        OPENSSL_NPN_NEGOTIATED) {
        return SSL_TLSEXT_ERR_ALERT_FATAL;
    }
    *out = selected;
    return SSL_TLSEXT_ERR_OK;
}
}  // namespace

class DownstreamTlsContext {
   public:
    ssl::context ssl_context{ssl::context::tls_server};
    std::chrono::milliseconds handshake_timeout;
};

std::shared_ptr<DownstreamTlsContext> loadDownstreamTls(const DownstreamTlsConfig& config) {
    if (config.handshake_timeout <= std::chrono::milliseconds::zero() ||
        config.handshake_timeout > std::chrono::minutes(1)) {
        throw std::invalid_argument("server.tls.handshake_timeout_ms must be in [1,60000]");
    }
    auto context = std::make_shared<DownstreamTlsContext>();
    context->handshake_timeout = config.handshake_timeout;
    auto& ssl_context = context->ssl_context;
    auto* native = ssl_context.native_handle();
    if (SSL_CTX_set_min_proto_version(native, TLS1_2_VERSION) != 1) {
        throw std::runtime_error("server.tls: cannot set the minimum TLS version");
    }
    SSL_CTX_set_options(native, SSL_OP_NO_COMPRESSION | SSL_OP_NO_RENEGOTIATION);
    SSL_CTX_set_alpn_select_cb(native, selectHttp11, nullptr);
    // Encrypted keys are not supported; never prompt on stdin during startup.
    SSL_CTX_set_default_passwd_cb(native, [](char*, int, int, void*) { return 0; });
    ErrorCode error;
    ssl_context.use_certificate_chain_file(config.certificate_chain_file, error);
    if (error) throw std::runtime_error("server.tls.certificate_chain_file: cannot load PEM chain");
    auto* leaf = SSL_CTX_get0_certificate(native);
    if (!leaf || X509_cmp_current_time(X509_get0_notBefore(leaf)) >= 0 ||
        X509_cmp_current_time(X509_get0_notAfter(leaf)) <= 0) {
        throw std::runtime_error(
            "server.tls.certificate_chain_file: leaf certificate is not currently valid");
    }
    ssl_context.use_private_key_file(config.private_key_file, ssl::context::pem, error);
    if (error || SSL_CTX_check_private_key(native) != 1) {
        throw std::runtime_error("server.tls.private_key_file: unreadable or mismatched PEM key");
    }
    return context;
}

struct DownstreamTransport::TlsStream {
    ssl::stream<tcp::socket&> stream;
    TlsStream(tcp::socket& socket, ssl::context& context) : stream(socket, context) {}
};

DownstreamTransport::DownstreamTransport(tcp::socket socket,
                                         std::shared_ptr<DownstreamTlsContext> tls)
    : socket_(std::move(socket)), context_(std::move(tls)) {}

DownstreamTransport::~DownstreamTransport() = default;

std::chrono::milliseconds DownstreamTransport::handshakeTimeout() const noexcept {
    return context_->handshake_timeout;
}

Awaitable<void> DownstreamTransport::handshake(ErrorCode& error) {
    tls_ = std::make_unique<TlsStream>(socket_, context_->ssl_context);
    return tls_->stream.async_handshake(ssl::stream_base::server,
                                        asio::redirect_error(use_awaitable, error));
}

Awaitable<std::size_t> DownstreamTransport::readSome(asio::mutable_buffer buffer,
                                                     ErrorCode& error) {
    if (!context_)
        return socket_.async_read_some(buffer, asio::redirect_error(use_awaitable, error));
    if (!tls_) throw std::logic_error("TLS read before handshake");
    return tls_->stream.async_read_some(buffer, asio::redirect_error(use_awaitable, error));
}

Awaitable<std::size_t> DownstreamTransport::writeAll(asio::const_buffer buffer, ErrorCode& error) {
    if (!context_)
        return asio::async_write(socket_, buffer, asio::redirect_error(use_awaitable, error));
    if (!tls_) throw std::logic_error("TLS write before handshake");
    return asio::async_write(tls_->stream, buffer, asio::redirect_error(use_awaitable, error));
}

Awaitable<void> DownstreamTransport::shutdownTls(ErrorCode& error) {
    return tls_->stream.async_shutdown(asio::redirect_error(use_awaitable, error));
}

}  // namespace pulsegate::net
