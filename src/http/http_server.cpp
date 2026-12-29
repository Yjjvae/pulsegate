#include "pulsegate/http/http_server.h"

#include <algorithm>
#include <atomic>
#include <boost/asio/dispatch.hpp>
#include <boost/asio/write.hpp>
#include <boost/system/system_error.hpp>
#include <exception>
#include <iostream>
#include <stdexcept>
#include <string>
#include <utility>

#include "pulsegate/core/version.h"
#include "pulsegate/http/reverse_proxy.h"
#include "pulsegate/runtime/coroutine_guard.h"
#include "pulsegate/runtime/scope_exit.h"

namespace pulsegate::http {
namespace {

void logCoroutineFailure(std::string_view operation, std::exception_ptr error) {
    try {
        if (error) {
            std::rethrow_exception(error);
        }
    } catch (const std::exception& exception) {
        std::cerr << "Coroutine failure in " << operation << ": " << exception.what() << '\n';
    } catch (...) {
        std::cerr << "Coroutine failure in " << operation << ": unknown exception\n";
    }
}

bool isPositive(std::chrono::milliseconds value) {
    return value > std::chrono::milliseconds::zero();
}

std::string methodName(HttpMethod method) {
    switch (method) {
        case HttpMethod::Get:
            return "GET";
        case HttpMethod::Head:
            return "HEAD";
        case HttpMethod::Post:
            return "POST";
        case HttpMethod::Put:
            return "PUT";
        case HttpMethod::Delete:
            return "DELETE";
        case HttpMethod::Options:
            return "OPTIONS";
        case HttpMethod::Unknown:
            return "UNKNOWN";
    }
    return "UNKNOWN";
}

std::string safeTarget(std::string_view target) {
    const auto query = target.find('?');
    return std::string(query == std::string_view::npos ? target : target.substr(0, query));
}

}  // namespace

const char* toString(StopReason reason) noexcept {
    switch (reason) {
        case StopReason::None:
            return "none";
        case StopReason::PeerClosed:
            return "peer_closed";
        case StopReason::ProtocolError:
            return "protocol_error";
        case StopReason::HeaderTimeout:
            return "header_timeout";
        case StopReason::BodyTimeout:
            return "body_timeout";
        case StopReason::IdleTimeout:
            return "idle_timeout";
        case StopReason::ServerShutdown:
            return "server_shutdown";
        case StopReason::ResourceLimit:
            return "resource_limit";
        case StopReason::InternalError:
            return "internal_error";
        case StopReason::TlsHandshakeFailed:
            return "tls_handshake_failed";
        case StopReason::TlsHandshakeTimeout:
            return "tls_handshake_timeout";
        case StopReason::TlsTransportError:
            return "tls_transport_error";
        case StopReason::TlsShutdownTimeout:
            return "tls_shutdown_timeout";
    }
    return "unknown";
}

SessionRegistry::SessionRegistry(std::size_t maximum_sessions)
    : maximum_sessions_(maximum_sessions) {
    if (maximum_sessions_ == 0) {
        throw std::invalid_argument("session registry requires a positive connection limit");
    }
}

bool SessionRegistry::tryAdd(SessionId id, const std::shared_ptr<HttpSession>& session) {
    std::scoped_lock lock(mutex_);
    pruneExpiredLocked();
    if (draining_ || sessions_.size() >= maximum_sessions_) {
        return false;
    }
    return sessions_.emplace(id, session).second;
}

void SessionRegistry::recordRejected(StopReason reason) {
    std::scoped_lock lock(mutex_);
    ++closed_counts_[reason];
}

void SessionRegistry::remove(SessionId id, StopReason reason) {
    std::scoped_lock lock(mutex_);
    if (sessions_.erase(id) != 0) {
        ++closed_counts_[reason];
    }
}

void SessionRegistry::beginDrain() {
    {
        std::scoped_lock lock(mutex_);
        draining_ = true;
    }
    for (const auto& session : liveSessions()) {
        session->beginDrain();
    }
}

void SessionRegistry::forceCloseAll() {
    for (const auto& session : liveSessions()) {
        session->stop(StopReason::ServerShutdown);
    }
}

std::size_t SessionRegistry::size() const {
    std::scoped_lock lock(mutex_);
    const_cast<SessionRegistry*>(this)->pruneExpiredLocked();
    return sessions_.size();
}

std::size_t SessionRegistry::closedCount(StopReason reason) const {
    std::scoped_lock lock(mutex_);
    const auto iterator = closed_counts_.find(reason);
    return iterator == closed_counts_.end() ? 0 : iterator->second;
}

std::vector<std::shared_ptr<HttpSession>> SessionRegistry::liveSessions() {
    std::vector<std::shared_ptr<HttpSession>> result;
    std::scoped_lock lock(mutex_);
    for (auto iterator = sessions_.begin(); iterator != sessions_.end();) {
        if (auto session = iterator->second.lock()) {
            result.push_back(std::move(session));
            ++iterator;
        } else {
            iterator = sessions_.erase(iterator);
        }
    }
    return result;
}

void SessionRegistry::pruneExpiredLocked() {
    for (auto iterator = sessions_.begin(); iterator != sessions_.end();) {
        if (iterator->second.expired()) {
            iterator = sessions_.erase(iterator);
        } else {
            ++iterator;
        }
    }
}

HttpSession::HttpSession(net::tcp::socket socket, std::shared_ptr<Router> router,
                         std::shared_ptr<SessionRegistry> registry,
                         std::shared_ptr<Observability> observability, SessionId id,
                         SessionLimits limits, std::shared_ptr<net::DownstreamTlsContext> tls)
    : transport_(std::move(socket), std::move(tls)),
      router_(std::move(router)),
      limits_(limits),
      input_(limits_.read_chunk_bytes, limits_.max_buffer_bytes),
      parser_(limits_.parser),
      registry_(std::move(registry)),
      observability_(std::move(observability)),
      id_(id),
      deadline_(std::make_shared<net::Deadline>(transport_.socket().get_executor())) {
    if (!router_ || !registry_ || !observability_) {
        throw std::invalid_argument("HTTP session requires a router and session registry");
    }
    if (limits_.read_chunk_bytes == 0 || limits_.max_buffer_bytes < limits_.read_chunk_bytes ||
        limits_.max_buffer_bytes < limits_.parser.max_header_bytes ||
        limits_.max_buffer_bytes - limits_.parser.max_header_bytes <
            limits_.parser.max_body_bytes ||
        !isPositive(limits_.header_timeout) || !isPositive(limits_.body_timeout) ||
        !isPositive(limits_.idle_timeout)) {
        throw std::invalid_argument("HTTP session limits are outside safe bounds");
    }
}

void HttpSession::start() {
    const auto self = shared_from_this();
    runtime::spawnGuarded(transport_.socket().get_executor(), "http_session", self->run(),
                          [self](std::string_view operation, std::exception_ptr error) {
                              self->closeInExecutor(StopReason::InternalError);
                              logCoroutineFailure(operation, error);
                          });
}

void HttpSession::stop(StopReason reason) {
    const auto self = shared_from_this();
    net::asio::dispatch(transport_.socket().get_executor(),
                        [self, reason] { self->stopInExecutor(reason); });
}

void HttpSession::beginDrain() {
    const auto self = shared_from_this();
    net::asio::dispatch(transport_.socket().get_executor(),
                        [self] { self->beginDrainInExecutor(); });
}

SessionState HttpSession::state() const noexcept {
    return state_;
}

StopReason HttpSession::stopReason() const noexcept {
    return stop_reason_;
}

net::Awaitable<void> HttpSession::run() {
    // A member coroutine stores only `this`; keep the Session alive across its
    // suspension points rather than relying on the weak registry or timer.
    [[maybe_unused]] const auto self = shared_from_this();
    observability_->metrics().coroutineStarted();
    const auto mark_finished =
        runtime::makeScopeExit([this] { observability_->metrics().coroutineFinished(); });
    if (state_ == SessionState::Created) {
        state_ = SessionState::Running;
    }
    if (state_ == SessionState::Running && transport_.usesTls()) {
        handshaking_ = true;
        deadline_->arm(transport_.handshakeTimeout(), [weak = weak_from_this()] {
            if (auto session = weak.lock())
                session->stopInExecutor(StopReason::TlsHandshakeTimeout);
        });
        net::ErrorCode error;
        co_await transport_.handshake(error);
        handshaking_ = false;
        deadline_->disarm();
        if (error || state_ == SessionState::Closed) {
            closeInExecutor(StopReason::TlsHandshakeFailed);
            co_return;
        }
        graceful_tls_close_ = true;
    }
    while (state_ == SessionState::Running || state_ == SessionState::Draining) {
        auto request = co_await readRequest();
        if (!request || state_ == SessionState::Closing || state_ == SessionState::Closed) {
            break;
        }

        const bool close_after_response = !request->keepAlive();
        const bool head_request = request->method == HttpMethod::Head;
        const auto request_started = std::chrono::steady_clock::now();
        const auto method = methodName(request->method);
        const auto target = safeTarget(request->target);
        response_bytes_ = 0;
        net::ErrorCode endpoint_error;
        const auto peer = transport_.socket().remote_endpoint(endpoint_error);
        RequestContext context{
            .executor = transport_.socket().get_executor(),
            .request_id = router_->nextRequestId(),
            .peer = endpoint_error ? net::tcp::endpoint{} : peer,
            .downstream = weak_from_this(),
            .set_current_proxy =
                [weak = weak_from_this()](std::weak_ptr<ProxySession> proxy) {
                    if (auto session = weak.lock()) {
                        // A pool wait may have outlived the downstream drain deadline.
                        if (session->state_ == SessionState::Closing ||
                            session->state_ == SessionState::Closed) {
                            if (auto active = proxy.lock())
                                active->cancel(ProxyStopReason::ServerShutdown);
                            return;
                        }
                        session->current_proxy_ = std::move(proxy);
                    }
                },
            .write_downstream = [weak =
                                     weak_from_this()](std::string bytes) -> net::Awaitable<bool> {
                if (auto session = weak.lock()) {
                    co_return co_await session->writeDownstream(std::move(bytes));
                }
                co_return false;
            },
            .cancel_downstream_write =
                [weak = weak_from_this()] {
                    if (auto session = weak.lock()) {
                        if (session->transport_.usesTls()) {
                            session->stopInExecutor(StopReason::TlsTransportError);
                        } else {
                            net::ErrorCode ignored;
                            session->transport_.socket().cancel(ignored);
                        }
                    }
                },
            .observability = observability_,
            .quota_cancel = quota_cancel_.slot(),
            .downstream_tls = transport_.usesTls()};
        IncomingBody upload;
        if (parser_.readingBody()) {
            if (!parser_.chunked()) upload.length = parser_.fixedLength();
            upload.read = [this](std::string& out) { return readBodyPiece(out); };
            upload.cancel = [this] { closeInExecutor(StopReason::BodyTimeout); };
            context.upload = &upload;
        }
        HttpResponse response;
        try {
            response = co_await router_->handle(context, std::move(*request));
        } catch (const boost::system::system_error& error) {
            if (error.code() == net::asio::error::operation_aborted &&
                (state_ == SessionState::Closing || state_ == SessionState::Closed))
                break;
            throw;
        }
        current_proxy_.reset();
        // Admission or upstream failure can finish before the client has sent
        // its body. Those unread bytes must never become another request.
        if (parser_.state() != ParseState::Complete) response.close_connection = true;
        if (state_ == SessionState::Closed) break;
        if (response.abort_stream) graceful_tls_close_ = false;
        if (!response.already_written) {
            co_await writeResponse(response, head_request);
        }
        const auto duration = std::chrono::duration_cast<std::chrono::microseconds>(
            std::chrono::steady_clock::now() - request_started);
        observability_->metrics().recordHttp(method, response.status_code, context.route_name,
                                             duration);
        if (!observability_->logger().logAccess({.request_id = context.request_id,
                                                 .method = method,
                                                 .target = target,
                                                 .status = response.status_code,
                                                 .duration = duration,
                                                 .bytes_in = parser_.decodedBytes(),
                                                 .bytes_out = response_bytes_,
                                                 .upstream = std::move(context.upstream),
                                                 .outcome = std::move(context.proxy_outcome)})) {
            observability_->metrics().recordLogDrop();
        }
        served_request_ = true;
        if (response.close_connection || close_after_response || state_ == SessionState::Draining ||
            state_ == SessionState::Closing || state_ == SessionState::Closed) {
            break;
        }
        parser_.reset();
    }

    // No read/write remains in flight here. Send close_notify for ordinary closes
    // but don't let a peer withholding its reply retain a registry slot.
    if (graceful_tls_close_ && state_ != SessionState::Closed) {
        deadline_->arm(std::chrono::seconds(1), [weak = weak_from_this()] {
            if (auto session = weak.lock()) session->stopInExecutor(StopReason::TlsShutdownTimeout);
        });
        net::ErrorCode error;
        co_await transport_.shutdownTls(error);
        deadline_->disarm();
        if (error && stop_reason_ == StopReason::None) stop_reason_ = StopReason::TlsTransportError;
    }
    if (state_ != SessionState::Closed) {
        closeInExecutor(stop_reason_ == StopReason::None ? StopReason::PeerClosed : stop_reason_);
    }
}

net::Awaitable<std::optional<HttpRequest>> HttpSession::readRequest() {
    std::string unused;
    bool buffered = false;
    send_continue_ = false;
    for (;;) {
        const auto result = buffered ? parser_.parse(input_) : parser_.next(input_, unused, 1);
        if (result == ParseResult::HeadersReady) {
            if (!parser_.readingBody()) co_return parser_.takeRequest();
            // Small fixed bodies keep the existing single-write proxy path.
            if (parser_.chunked() || parser_.fixedLength() > IncomingBody::kSliceBytes ||
                parser_.expectsContinue()) {
                send_continue_ = parser_.expectsContinue();
                co_return parser_.takeHeaders();
            }
            buffered = true;
            continue;
        }
        if (result == ParseResult::Complete) co_return parser_.takeRequest();
        if (result != ParseResult::NeedMore) {
            stop_reason_ = StopReason::ProtocolError;
            co_await writeParserError(result);
            co_return std::nullopt;
        }
        if (!co_await readMore()) co_return std::nullopt;
    }
}

net::Awaitable<ParseResult> HttpSession::readBodyPiece(std::string& out) {
    out.clear();
    for (;;) {
        const auto result = parser_.next(input_, out, IncomingBody::kSliceBytes - out.size());
        if (result == ParseResult::BodyReady) {
            if (out.size() == IncomingBody::kSliceBytes || !input_.readableBytes())
                co_return result;
            continue;
        }
        if (result != ParseResult::NeedMore) {
            if (result == ParseResult::Complete && !out.empty()) co_return ParseResult::BodyReady;
            if (result != ParseResult::Complete && stop_reason_ == StopReason::None)
                stop_reason_ = StopReason::ProtocolError;
            co_return result;
        }
        // Never wait for more input before writing a decoded prefix already in hand.
        if (!out.empty()) co_return ParseResult::BodyReady;
        if (send_continue_) {
            send_continue_ = false;
            armReadDeadline();
            net::ErrorCode error;
            constexpr std::string_view ack{"HTTP/1.1 100 Continue\r\n\r\n"};
            co_await transport_.writeAll(net::asio::buffer(ack), error);
            deadline_->disarm();
            if (error) {
                closeInExecutor(StopReason::PeerClosed);
                co_return ParseResult::BadRequest;
            }
        }
        if (!co_await readMore()) co_return ParseResult::BadRequest;
    }
}

net::Awaitable<bool> HttpSession::readMore() {
    const auto room = limits_.max_buffer_bytes - input_.readableBytes();
    const auto n = std::min(limits_.read_chunk_bytes, room);
    if (n == 0) {
        closeInExecutor(StopReason::ResourceLimit);
        co_return false;
    }
    auto writable = input_.prepare(n).first(n);
    armReadDeadline();
    reading_ = true;
    const auto cleanup = runtime::makeScopeExit([this] {
        reading_ = false;
        deadline_->disarm();
    });
    net::ErrorCode error;
    const auto count = co_await transport_.readSome(net::asio::buffer(writable.data(), n), error);
    input_.commit(count);
    if (error || count == 0) {
        if (transport_.usesTls() && error != net::asio::error::eof) {
            graceful_tls_close_ = false;
            closeInExecutor(StopReason::TlsTransportError);
        } else if (stop_reason_ == StopReason::None) {
            stop_reason_ = StopReason::PeerClosed;
        }
        co_return false;
    }
    co_return true;
}

net::Awaitable<void> HttpSession::writeResponse(const HttpResponse& response, bool head_request) {
    auto bytes = response.serialize(head_request);
    response_bytes_ += bytes.size();
    observability_->metrics().addOutputBufferBytes(bytes.size());
    const auto remove_buffered = runtime::makeScopeExit(
        [this, size = bytes.size()] { observability_->metrics().removeOutputBufferBytes(size); });
    net::ErrorCode error;
    co_await transport_.writeAll(net::asio::buffer(bytes), error);
    if (error && transport_.usesTls()) closeInExecutor(StopReason::TlsTransportError);
    if (error && stop_reason_ == StopReason::None) {
        stop_reason_ = StopReason::PeerClosed;
    }
}

net::Awaitable<bool> HttpSession::writeDownstream(std::string bytes) {
    response_bytes_ += bytes.size();
    observability_->metrics().addOutputBufferBytes(bytes.size());
    const auto remove_buffered = runtime::makeScopeExit(
        [this, size = bytes.size()] { observability_->metrics().removeOutputBufferBytes(size); });
    net::ErrorCode error;
    co_await transport_.writeAll(net::asio::buffer(bytes), error);
    if (error && transport_.usesTls()) closeInExecutor(StopReason::TlsTransportError);
    if (error) {
        if (stop_reason_ == StopReason::None) {
            stop_reason_ = StopReason::PeerClosed;
        }
        co_return false;
    }
    co_return true;
}

net::Awaitable<void> HttpSession::writeParserError(ParseResult result) {
    co_await writeResponse(makeRequestError(result), false);
}

void HttpSession::armReadDeadline() {
    StopReason reason = StopReason::HeaderTimeout;
    auto timeout = limits_.header_timeout;
    if (parser_.readingBody()) {
        reason = StopReason::BodyTimeout;
        timeout = limits_.body_timeout;
    } else if (served_request_ && parser_.state() == ParseState::RequestLine &&
               input_.readableBytes() == 0) {
        reason = StopReason::IdleTimeout;
        timeout = limits_.idle_timeout;
    }

    deadline_->arm(timeout, [weak = weak_from_this(), reason] {
        if (auto self = weak.lock()) {
            self->stopInExecutor(reason);
        }
    });
}

void HttpSession::stopInExecutor(StopReason reason) {
    closeInExecutor(reason);
}

void HttpSession::beginDrainInExecutor() {
    if (state_ == SessionState::Closing || state_ == SessionState::Closed) {
        return;
    }
    if (state_ == SessionState::Created || handshaking_) {
        closeInExecutor(StopReason::ServerShutdown);
        return;
    }
    state_ = SessionState::Draining;
    // A slow client must not keep shutdown alive. An in-flight write is left
    // alone so an already accepted request can receive its response.
    if (reading_) {
        closeInExecutor(StopReason::ServerShutdown);
    }
}

void HttpSession::closeInExecutor(StopReason reason) {
    if (state_ == SessionState::Closed || state_ == SessionState::Closing) {
        return;
    }
    state_ = SessionState::Closing;
    if (stop_reason_ == StopReason::None) {
        stop_reason_ = reason;
    }
    deadline_->disarm();
    quota_cancel_.emit(net::asio::cancellation_type::terminal);
    if (auto proxy = current_proxy_.lock()) {
        proxy->cancel(reason == StopReason::ServerShutdown ? ProxyStopReason::ServerShutdown
                                                           : ProxyStopReason::DownstreamClosed);
    }
    current_proxy_.reset();

    net::ErrorCode ignored;
    transport_.socket().cancel(ignored);
    transport_.socket().shutdown(net::tcp::socket::shutdown_both, ignored);
    transport_.socket().close(ignored);

    state_ = SessionState::Closed;
    if (!close_recorded_) {
        close_recorded_ = true;
        registry_->remove(id_, stop_reason_);
        observability_->metrics().connectionClosed();
    }
}

HttpServer::HttpServer(net::asio::io_context& context, net::ListenConfig config,
                       RequestHandler handler, SessionLimits limits)
    : HttpServer(
          context, config, RouterConfig{[&handler] {
              if (!handler) {
                  return makeDefaultRouter();
              }
              auto router = std::make_shared<Router>();
              router->add(Route{
                  .method = HttpMethod::Unknown,
                  .pattern = "/",
                  .name = "legacy_handler",
                  .prefix_match = true,
                  .handler = [handler = std::move(handler)](RequestContext&, HttpRequest request)
                      -> net::Awaitable<HttpResponse> { co_return handler(request); }});
              return router;
          }()},
          limits) {}

HttpServer::HttpServer(net::asio::io_context& context, net::ListenConfig config,
                       RouterConfig router_config, SessionLimits limits,
                       std::shared_ptr<Observability> observability,
                       std::shared_ptr<net::DownstreamTlsContext> tls)
    : registry_(std::make_shared<SessionRegistry>(limits.max_connections)),
      observability_(observability ? std::move(observability) : std::make_shared<Observability>()),
      drain_timer_(context) {
    auto router = std::move(router_config.router);
    if (!router) {
        throw std::invalid_argument("HTTP server requires a router");
    }
    router->setObservability(observability_);
    router->setReadyCallback([this] { return !isDraining(); });
    net::ErrorCode error;
    const auto endpoint = net::makeEndpoint(config, error);
    if (error) {
        throw boost::system::system_error(error, "parse HTTP server listen address");
    }

    auto next_session_id = std::make_shared<std::atomic<SessionId>>(1);
    listener_ = std::make_shared<net::Listener>(
        context, endpoint, config.backlog,
        [router = std::move(router), limits, registry = registry_, observability = observability_,
         next_session_id, tls = std::move(tls)](net::tcp::socket socket) {
            const auto id = next_session_id->fetch_add(1, std::memory_order_relaxed);
            auto session = std::make_shared<HttpSession>(std::move(socket), router, registry,
                                                         observability, id, limits, tls);
            if (registry->tryAdd(id, session)) {
                observability->metrics().connectionAccepted();
                session->start();
            } else {
                // The unregistered session owns and closes the accepted socket on destruction.
                registry->recordRejected(StopReason::ResourceLimit);
                observability->metrics().connectionRejected("resource_limit");
            }
        },
        [](std::string_view operation, std::exception_ptr exception) {
            logCoroutineFailure(operation, exception);
        });
}

void HttpServer::start() {
    listener_->start();
}

void HttpServer::stop() {
    listener_->stop();
    registry_->beginDrain();
    registry_->forceCloseAll();
}

void HttpServer::beginDrain(std::chrono::milliseconds grace,
                            std::function<void(bool drained)> on_complete) {
    if (grace <= std::chrono::milliseconds::zero()) {
        throw std::invalid_argument("drain grace period must be positive");
    }
    bool expected = false;
    if (!draining_.compare_exchange_strong(expected, true)) return;
    drain_finished_.store(false, std::memory_order_release);
    drain_deadline_expired_.store(false, std::memory_order_release);
    on_drain_complete_ = std::move(on_complete);
    listener_->stop();
    registry_->beginDrain();
    drain_timer_.expires_after(grace);
    drain_timer_.async_wait([this](const net::ErrorCode& error) {
        if (!error) {
            drain_deadline_expired_.store(true, std::memory_order_release);
            registry_->forceCloseAll();
            checkDrain();
        }
    });
    checkDrain();
}

bool HttpServer::isDraining() const noexcept {
    return draining_.load(std::memory_order_acquire);
}

void HttpServer::checkDrain() {
    if (drain_finished_.load(std::memory_order_acquire)) return;
    if (registry_->size() == 0) {
        finishDrain(!drain_deadline_expired_.load(std::memory_order_acquire));
        return;
    }
    auto poll = std::make_shared<net::asio::steady_timer>(drain_timer_.get_executor());
    poll->expires_after(std::chrono::milliseconds(10));
    poll->async_wait([this, poll](const net::ErrorCode& error) {
        if (!error) checkDrain();
    });
}

void HttpServer::finishDrain(bool drained) {
    bool expected = false;
    if (!drain_finished_.compare_exchange_strong(expected, true)) return;
    drain_timer_.cancel();
    if (on_drain_complete_) on_drain_complete_(drained);
}

net::tcp::endpoint HttpServer::localEndpoint() const {
    return listener_->localEndpoint();
}

std::size_t HttpServer::connectionCount() const {
    return registry_->size();
}

std::size_t HttpServer::closedCount(StopReason reason) const {
    return registry_->closedCount(reason);
}

std::shared_ptr<Observability> HttpServer::observability() const noexcept {
    return observability_;
}

std::shared_ptr<Router> HttpServer::makeDefaultRouter(
    std::optional<RateLimitConfig> global_rate_limit) {
    auto router = std::make_shared<Router>(std::move(global_rate_limit));
    const auto text = [](std::string body) {
        return
            [body = std::move(body)](RequestContext&, HttpRequest) -> net::Awaitable<HttpResponse> {
                HttpResponse response;
                response.body = body;
                response.headers.add("Content-Type", "text/plain");
                co_return response;
            };
    };
    const auto add_get_and_head = [&router](std::string path, std::string name,
                                            HttpHandler handler) {
        router->add(
            Route{.method = HttpMethod::Get, .pattern = path, .name = name, .handler = handler});
        router->add(Route{.method = HttpMethod::Head,
                          .pattern = std::move(path),
                          .name = std::move(name),
                          .handler = std::move(handler)});
    };
    add_get_and_head("/healthz", "healthz", text("ok\n"));
    add_get_and_head("/livez", "livez", text("alive\n"));
    const std::weak_ptr<Router> readiness_router = router;
    const auto ready = [readiness_router](RequestContext&,
                                          HttpRequest) -> net::Awaitable<HttpResponse> {
        HttpResponse response;
        const auto locked = readiness_router.lock();
        if (!locked || !locked->ready()) {
            response.status_code = 503;
            response.reason = "Service Unavailable";
            response.body = "draining\n";
        } else {
            response.body = "ready\n";
        }
        response.headers.add("Content-Type", "text/plain");
        co_return response;
    };
    add_get_and_head("/readyz", "readyz", ready);
    const std::weak_ptr<Router> weak_router = router;
    const auto metrics = [weak_router](RequestContext&,
                                       HttpRequest) -> net::Awaitable<HttpResponse> {
        HttpResponse response;
        if (const auto locked_router = weak_router.lock()) {
            if (const auto observability = locked_router->observability()) {
                observability->metrics().setReady(locked_router->ready());
                response.body = observability->renderPrometheus();
            }
        }
        response.headers.add("Content-Type", "text/plain; version=0.0.4");
        co_return response;
    };
    add_get_and_head("/metrics", "metrics", metrics);
    add_get_and_head("/api/version", "version",
                     text(std::string(pulsegate::core::version()) + "\n"));
    router->add(
        Route{.method = HttpMethod::Post,
              .pattern = "/echo",
              .name = "echo",
              .handler = [](RequestContext&, HttpRequest request) -> net::Awaitable<HttpResponse> {
                  HttpResponse response;
                  response.body = std::move(request.body);
                  response.headers.add("Content-Type", "application/octet-stream");
                  co_return response;
              }});
    return router;
}

}  // namespace pulsegate::http
