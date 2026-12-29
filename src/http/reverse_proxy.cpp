#include "pulsegate/http/reverse_proxy.h"

#include <algorithm>
#include <boost/asio/dispatch.hpp>
#include <boost/asio/ip/address.hpp>
#include <charconv>
#include <stdexcept>
#include <utility>

#include "pulsegate/runtime/scope_exit.h"

namespace pulsegate::http {
namespace {

bool positive(std::chrono::milliseconds value) {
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

bool hopByHop(const Header& header, const Headers& all) {
    static constexpr std::string_view fixed[] = {
        "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
        "te",         "trailer",    "transfer-encoding",  "upgrade"};
    if (std::find(std::begin(fixed), std::end(fixed), header.name) != std::end(fixed)) return true;
    for (const auto value : all.values("connection"))
        if (containsToken(value, header.name)) return true;
    return header.name == "host" || header.name == "content-length" ||
           header.name == "x-forwarded-for" || header.name == "x-forwarded-proto" ||
           header.name == "x-request-id";
}

// These are our trusted forwarding fields and the known aliases for origin
// authority/scheme. CGI-style application servers can map '-' and '_' to
// the same HTTP_* environment name, so strip mixed-separator spellings too.
// Private application headers outside this fixed set keep their old behavior.
bool untrustedForwardingHeader(std::string_view name) {
    static constexpr std::string_view fields[] = {
        "forwarded",         "x-forwarded-host",   "x-forwarded-port",
        "x-forwarded-ssl",   "x-forwarded-scheme", "x-forwarded-protocol",
        "x-forwarded-proto", "x-forwarded-for",    "x-request-id"};
    return std::any_of(std::begin(fields), std::end(fields), [name](std::string_view field) {
        return name.size() == field.size() &&
               std::equal(name.begin(), name.end(), field.begin(), [](char actual, char expected) {
                   return actual == expected || (actual == '_' && expected == '-');
               });
    });
}

bool matchesPublicAuthority(const HttpRequest& request, std::optional<std::string_view> configured,
                            bool downstream_tls) {
    if (!configured) return true;
    // A configured authority is an origin-form reverse proxy policy, not an
    // absolute-form forward proxy. The original authority is never used to dial.
    if (!request.target.starts_with('/') ||
        request.target.find_first_of("#\\") != std::string::npos) {
        return false;
    }
    const auto hosts = request.headers.values("host");
    if (hosts.size() != 1) return false;
    const auto port = downstream_tls ? 443U : 80U;
    const auto actual = canonicalPublicAuthority(hosts.front(), port);
    // The configured value is already canonical (except an explicitly kept
    // default port). Avoid parsing/allocating a policy string for every request.
    auto expected = *configured;
    const std::string_view suffix = downstream_tls ? ":443" : ":80";
    if (expected.ends_with(suffix)) expected.remove_suffix(suffix.size());
    return actual && *actual == expected;
}

void normalizePublicAuthority(ProxyLimits& limits) {
    if (!limits.public_authority) return;
    // Keep explicit ports until a request supplies its actual downstream scheme.
    auto canonical = canonicalPublicAuthority(*limits.public_authority, 0);
    if (!canonical) throw std::invalid_argument("invalid public authority");
    limits.public_authority = std::move(canonical);
}

std::string authority(const UpstreamEndpoint& upstream) {
    return upstream.host.find(':') == std::string::npos
               ? upstream.host + ":" + upstream.service
               : "[" + upstream.host + "]:" + upstream.service;
}

std::string serializeStreamingHead(const HttpResponse& response, std::string_view request_id,
                                   bool no_body, bool close,
                                   std::optional<std::size_t> fixed_length) {
    std::string bytes;
    bytes.append("HTTP/1.1 ");
    bytes.append(std::to_string(response.status_code));
    bytes.push_back(' ');
    bytes.append(response.reason);
    bytes.append("\r\n");
    for (const auto& header : response.headers.entries()) {
        if (header.name == "x-cache" || hopByHop(header, response.headers)) continue;
        bytes.append(header.name);
        bytes.append(": ");
        bytes.append(header.value);
        bytes.append("\r\n");
    }
    if (fixed_length) {
        bytes.append("Content-Length: ").append(std::to_string(*fixed_length)).append("\r\n");
    } else if (!no_body) {
        bytes.append("Transfer-Encoding: chunked\r\n");
    } else if (response.status_code != 204) {
        // HEAD and 304 may carry the length of the corresponding representation.
        const auto lengths = response.headers.values("content-length");
        if (lengths.size() == 1 && !lengths.front().empty() &&
            lengths.front().find_first_not_of("0123456789") == std::string_view::npos) {
            bytes.append("Content-Length: ").append(lengths.front()).append("\r\n");
        }
    }
    bytes.append("X-Request-Id: ").append(request_id);
    bytes.append(close ? "\r\nConnection: close\r\n\r\n" : "\r\nConnection: keep-alive\r\n\r\n");
    return bytes;
}

std::string chunkFrame(std::string body) {
    char prefix[2 * sizeof(std::size_t) + 2];
    auto end = std::to_chars(std::begin(prefix), std::end(prefix) - 2, body.size(), 16).ptr;
    *end++ = '\r';
    *end++ = '\n';
    body.insert(0, prefix, static_cast<std::size_t>(end - prefix));
    body.append("\r\n");
    return body;
}

std::string_view outcomeName(ProxyError error) {
    switch (error) {
        case ProxyError::None:
            return "complete";
        case ProxyError::LocalFailure:
            return "local_error";
        case ProxyError::DownstreamTimeout:
            return "downstream_timeout";
        case ProxyError::Cancelled:
            return "downstream_cancelled";
        case ProxyError::UnsupportedRequest:
            return "unsupported_request";
        case ProxyError::InvalidUpload:
            return "invalid_upload";
        case ProxyError::InvalidAuthority:
            return "invalid_authority";
        case ProxyError::UpstreamTruncated:
            return "truncated";
        case ProxyError::ConnectTimeout:
        case ProxyError::ResponseTimeout:
            return "timeout";
        case ProxyError::UpstreamProtocol:
            return "protocol_error";
        case ProxyError::UpstreamBodyTooLarge:
            return "body_too_large";
        case ProxyError::DnsFailure:
            return "dns_failure";
        case ProxyError::ConnectFailure:
            return "connect_failure";
        case ProxyError::Overloaded:
            return "overloaded";
        case ProxyError::NoHealthyUpstream:
            return "no_healthy_upstream";
        case ProxyError::CircuitOpen:
            return "circuit_open";
    }
    return "failure";
}

bool retryable(ProxyError error) {
    return error == ProxyError::DnsFailure || error == ProxyError::ConnectFailure ||
           error == ProxyError::ConnectTimeout || error == ProxyError::ResponseTimeout ||
           error == ProxyError::UpstreamTruncated;
}

HttpResponse rejection(RequestContext& context, ProxyError error) {
    context.proxy_outcome = outcomeName(error);
    if (context.observability)
        context.observability->metrics().recordUpstream(
            context.upstream.empty() ? "unavailable" : context.upstream, context.proxy_outcome);
    return makeProxyErrorResponse(error);
}

}  // namespace

std::optional<std::string> canonicalPublicAuthority(std::string_view value, unsigned default_port) {
    // Deliberately support unambiguous ASCII DNS names (including single
    // labels and IDNA A-labels), strict IPv4 and IPv6 literals. Do not accept
    // credentials, scheme, URI suffix, ambiguous number syntax, zone IDs or
    // percent/whitespace encoding. Bound work before any allocations.
    if (value.empty() || value.size() > 260) return std::nullopt;
    std::string_view host;
    std::string_view port;
    std::string result;
    if (value.starts_with('[')) {
        const auto close = value.find(']');
        if (close == std::string_view::npos || close <= 1) return std::nullopt;
        host = value.substr(1, close - 1);
        if (!std::all_of(host.begin(), host.end(), [](char c) {
                return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F') ||
                       c == ':' || c == '.';
            })) {
            return std::nullopt;
        }
        if (close + 1 != value.size()) {
            if (value[close + 1] != ':') return std::nullopt;
            port = value.substr(close + 2);
            if (port.empty()) return std::nullopt;
        }
        boost::system::error_code error;
        const auto address = boost::asio::ip::make_address_v6(host, error);
        if (error) return std::nullopt;
        result = "[" + address.to_string() + "]";
    } else {
        const auto colon = value.find(':');
        host = value.substr(0, colon);
        if (colon != std::string_view::npos) {
            port = value.substr(colon + 1);
            if (port.empty()) return std::nullopt;
        }
        if (host.empty() || host.size() > 253) return std::nullopt;
        const auto digit = [](char c) { return c >= '0' && c <= '9'; };
        const auto alpha = [](char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); };
        if (std::all_of(host.begin(), host.end(), [&](char c) { return digit(c) || c == '.'; })) {
            boost::system::error_code error;
            const auto address = boost::asio::ip::make_address_v4(host, error);
            if (error) return std::nullopt;
            result = address.to_string();
        } else {
            // No trailing dot, empty label, or leading/trailing hyphen.
            if (host.back() == '.') return std::nullopt;
            // HTTP clients can interpret a name ending in a numeric label as
            // an alternative IPv4 literal. Accept only the strict IPv4 arm above.
            const auto last_label =
                host.substr(host.rfind('.') == std::string_view::npos ? 0 : host.rfind('.') + 1);
            const auto hex = [&](char c) {
                return digit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            };
            if (std::all_of(last_label.begin(), last_label.end(), digit) ||
                ((last_label.starts_with("0x") || last_label.starts_with("0X")) &&
                 std::all_of(last_label.begin() + 2, last_label.end(), hex))) {
                return std::nullopt;
            }
            while (!host.empty()) {
                const auto dot = host.find('.');
                const auto label = host.substr(0, dot);
                if (label.empty() || label.size() > 63 || label.front() == '-' ||
                    label.back() == '-')
                    return std::nullopt;
                if (!result.empty()) result.push_back('.');
                for (const char c : label) {
                    if (!alpha(c) && !digit(c) && c != '-') return std::nullopt;
                    result.push_back(c >= 'A' && c <= 'Z' ? static_cast<char>(c + ('a' - 'A')) : c);
                }
                if (dot == std::string_view::npos) break;
                host.remove_prefix(dot + 1);
            }
        }
    }
    if (!port.empty()) {
        // Exclude noncanonical leading zeroes, signs, empty or out-of-range ports.
        if (port.front() == '0') return std::nullopt;
        unsigned number = 0;
        const auto* end = port.data() + port.size();
        const auto parsed = std::from_chars(port.data(), end, number);
        if (parsed.ec != std::errc{} || parsed.ptr != end || number == 0 || number > 65535)
            return std::nullopt;
        // Only the actual downstream scheme's default port is equivalent to no port.
        if (number != default_port) result.append(":").append(port);
    }
    return result;
}

std::string serializeUpstreamRequest(const HttpRequest& request, const UpstreamEndpoint& upstream,
                                     const RequestContext& context,
                                     std::optional<std::string_view> public_authority) {
    std::optional<std::string> canonical;
    if (public_authority) {
        canonical =
            canonicalPublicAuthority(*public_authority, context.downstream_tls ? 443U : 80U);
        if (!canonical || !matchesPublicAuthority(request, *canonical, context.downstream_tls))
            throw std::invalid_argument("request does not match configured public authority");
    }
    std::string bytes;
    bytes.reserve(256 + request.body.size());
    bytes.append(methodName(request.method));
    bytes.push_back(' ');
    bytes.append(request.target.empty() ? "/" : request.target);
    bytes.append(" HTTP/1.1\r\n");
    for (const auto& header : request.headers.entries()) {
        if (hopByHop(header, request.headers) || untrustedForwardingHeader(header.name)) continue;
        bytes.append(header.name);
        bytes.append(": ");
        bytes.append(header.value);
        bytes.append("\r\n");
    }
    bytes.append("Host: ");
    bytes.append(authority(upstream));
    bytes.append("\r\n");
    if (canonical) bytes.append("X-Forwarded-Host: ").append(*canonical).append("\r\n");
    bytes.append("X-Forwarded-For: ");
    bytes.append(context.peer.address().is_unspecified() ? "unknown"
                                                         : context.peer.address().to_string());
    bytes.append(context.downstream_tls ? "\r\nX-Forwarded-Proto: https"
                                        : "\r\nX-Forwarded-Proto: http");
    bytes.append("\r\nX-Request-Id: ");
    bytes.append(context.request_id);
    if (context.upload && !context.upload->length) {
        bytes.append("\r\nTransfer-Encoding: chunked");
    } else {
        bytes.append("\r\nContent-Length: ")
            .append(std::to_string(context.upload ? *context.upload->length : request.body.size()));
    }
    bytes.append("\r\nConnection: keep-alive\r\n\r\n");
    if (!context.upload) bytes.append(request.body);
    return bytes;
}

HttpResponse makeProxyErrorResponse(ProxyError error) {
    HttpResponse response;
    response.close_connection = false;
    switch (error) {
        case ProxyError::DnsFailure:
        case ProxyError::ConnectFailure:
        case ProxyError::UpstreamProtocol:
        case ProxyError::UpstreamTruncated:
        case ProxyError::UpstreamBodyTooLarge:
            response.status_code = 502;
            response.reason = "Bad Gateway";
            response.body = "bad gateway\n";
            break;
        case ProxyError::ConnectTimeout:
        case ProxyError::ResponseTimeout:
            response.status_code = 504;
            response.reason = "Gateway Timeout";
            response.body = "gateway timeout\n";
            break;
        case ProxyError::LocalFailure:
            response.status_code = 500;
            response.reason = "Internal Server Error";
            response.body = "internal server error\n";
            break;
        case ProxyError::DownstreamTimeout:
        case ProxyError::Cancelled:
            response.status_code = 503;
            response.reason = "Service Unavailable";
            response.body = "upstream transaction cancelled\n";
            break;
        case ProxyError::NoHealthyUpstream:
            response.status_code = 503;
            response.reason = "Service Unavailable";
            response.body = "no healthy upstream\n";
            break;
        case ProxyError::CircuitOpen:
            response.status_code = 503;
            response.reason = "Service Unavailable";
            response.body = "upstream circuit is open\n";
            break;
        case ProxyError::Overloaded:
            response.status_code = 503;
            response.reason = "Service Unavailable";
            response.body = "gateway is overloaded\n";
            break;
        case ProxyError::InvalidUpload:
        case ProxyError::InvalidAuthority:
            response.status_code = 400;
            response.reason = "Bad Request";
            response.body = "bad request\n";
            break;
        case ProxyError::UnsupportedRequest:
            response.status_code = 501;
            response.reason = "Not Implemented";
            response.body = "upstream upgrade is not supported\n";
            break;
        case ProxyError::None:
            return response;
    }
    response.headers.add("Content-Type", "text/plain");
    return response;
}

ProxySession::ProxySession(net::asio::any_io_executor executor,
                           net::asio::io_context::executor_type base_executor,
                           UpstreamEndpoint upstream, ProxyLimits limits, UpstreamLease lease)
    : executor_(std::move(executor)),
      upstream_(std::move(upstream)),
      limits_(limits),
      lease_(std::move(lease)),
      phase_deadline_(std::make_shared<net::Deadline>(executor_)),
      total_deadline_(std::make_shared<net::Deadline>(executor_)),
      input_(limits_.read_chunk_bytes, limits_.max_buffer_bytes),
      parser_(limits_.response_parser) {
    if (upstream_.host.empty() || upstream_.service.empty() || limits_.read_chunk_bytes == 0 ||
        limits_.max_buffer_bytes < limits_.read_chunk_bytes || !positive(limits_.dns_timeout) ||
        !positive(limits_.connect_timeout) || !positive(limits_.response_timeout) ||
        !positive(limits_.downstream_write_timeout) || !positive(limits_.total_timeout))
        throw std::invalid_argument("proxy configuration is outside safe bounds");
    normalizePublicAuthority(limits_);
    if (lease_ && lease_->connection_ && lease_->connection_->transport) {
        connection_ = lease_->connection_->transport;
    } else {
        connection_ = std::make_shared<UpstreamConnection>(base_executor, upstream_);
    }
}

net::Awaitable<ProxyResult> ProxySession::forward(RequestContext& context, HttpRequest request) {
    co_return co_await forwardUntil(context, request,
                                    std::chrono::steady_clock::now() + limits_.total_timeout);
}

net::Awaitable<ProxyResult> ProxySession::forwardUntil(
    RequestContext& context, const HttpRequest& request,
    std::chrono::steady_clock::time_point deadline) {
    [[maybe_unused]] const auto self = shared_from_this();
    if (!matchesPublicAuthority(request, limits_.public_authority, context.downstream_tls)) {
        co_return ProxyResult{
            .error = ProxyError::InvalidAuthority, .response = {}, .upstream = upstream_};
    }
    const auto connection = request.headers.get("connection");
    if (request.headers.contains("upgrade") ||
        (connection.has_value() && containsToken(*connection, "upgrade"))) {
        co_return ProxyResult{
            .error = ProxyError::UnsupportedRequest, .response = {}, .upstream = upstream_};
    }
    if (!context.write_downstream) {
        co_return ProxyResult{
            .error = ProxyError::LocalFailure, .response = {}, .upstream = upstream_};
    }
    const auto now = std::chrono::steady_clock::now();
    if (stop_reason_ != ProxyStopReason::None)
        co_return ProxyResult{.error = errorForStopReason(), .response = {}, .upstream = upstream_};
    if (now >= deadline)
        co_return ProxyResult{
            .error = ProxyError::ResponseTimeout, .response = {}, .upstream = upstream_};
    total_deadline_->arm(deadline - now, [weak = weak_from_this()] {
        if (auto locked = weak.lock()) locked->cancelInExecutor(ProxyStopReason::TotalTimeout);
    });
    const auto cleanup = runtime::makeScopeExit([this] { disarmTimers(); });
    const bool reused = connection_->isOpen();
    if (!reused && (!co_await resolve() || !co_await connect(context))) {
        co_return ProxyResult{.error = errorForStopReason(), .response = {}, .upstream = upstream_};
    }
    {
        const auto bytes =
            serializeUpstreamRequest(request, upstream_, context, limits_.public_authority);
        auto sent = co_await sendRequest(bytes, reused);
        if (sent.stale_before_send) {
            // The old physical socket was retired before any write. Keep the
            // original exclusive lease, its conservative age/reuse budget,
            // endpoint admission and absolute deadline. This is not replay.
            const auto deadlineExpired = [this, deadline] {
                // The total timer's callback may already be queued. Check the
                // absolute deadline before each new phase of the replacement.
                if (std::chrono::steady_clock::now() >= deadline)
                    cancelInExecutor(ProxyStopReason::TotalTimeout);
                return stop_reason_ != ProxyStopReason::None;
            };
            if (deadlineExpired() || !co_await resolve() || deadlineExpired() ||
                !co_await connect(context) || deadlineExpired()) {
                co_return ProxyResult{
                    .error = errorForStopReason(), .response = {}, .upstream = upstream_};
            }
            sent = co_await sendRequest(bytes, false);
        }
        if (sent.error) {
            co_return ProxyResult{
                .error = errorForStopReason(), .response = {}, .upstream = upstream_};
        }
    }
    if (context.upload) {
        cancel_upload_ = context.upload->cancel;
        const auto clear_upload = runtime::makeScopeExit([this] { cancel_upload_ = {}; });
        for (;;) {
            std::string part;
            ParseResult parsed;
            {
                reading_upload_ = true;
                const auto done = runtime::makeScopeExit([this] { reading_upload_ = false; });
                parsed = co_await context.upload->read(part);
            }
            if (stop_reason_ != ProxyStopReason::None)
                co_return ProxyResult{
                    .error = errorForStopReason(), .response = {}, .upstream = upstream_};
            if (parsed != ParseResult::BodyReady && parsed != ParseResult::Complete) {
                // A partial upload cannot be reused; omit the terminating chunk.
                co_return ProxyResult{.error = ProxyError::InvalidUpload,
                                      .response = makeRequestError(parsed),
                                      .upstream = upstream_};
            }
            if (parsed == ParseResult::Complete && context.upload->length) break;
            auto bytes = context.upload->length ? std::move(part) : chunkFrame(std::move(part));
            const auto sent = co_await sendRequest(bytes, false);
            if (sent.error)
                co_return ProxyResult{
                    .error = errorForStopReason(), .response = {}, .upstream = upstream_};
            if (parsed == ParseResult::Complete) break;
        }
    }
    cancel_write_ = context.cancel_downstream_write;
    co_return co_await forwardResponse(context, request.method == HttpMethod::Head,
                                       !request.keepAlive());
}

net::Awaitable<bool> ProxySession::resolve() {
    state_ = ProxyState::Resolving;
    armPhase(limits_.dns_timeout, ProxyStopReason::DnsTimeout);
    net::ErrorCode error;
    lookup_ = std::make_shared<net::ResolveOperation>(executor_);
    resolved_ = co_await lookup_->resolve(upstream_.host, upstream_.service, error);
    lookup_.reset();
    phase_deadline_->disarm();
    if (stop_reason_ != ProxyStopReason::None) co_return false;
    if (error || resolved_.empty()) {
        stop_reason_ = ProxyStopReason::InternalError;
        co_return false;
    }
    co_return true;
}

net::Awaitable<bool> ProxySession::connect(const RequestContext& context) {
    state_ = ProxyState::Connecting;
    armPhase(limits_.connect_timeout, ProxyStopReason::ConnectTimeout);
    const auto started = std::chrono::steady_clock::now();
    const auto error = co_await connection_->connect(resolved_);
    const auto elapsed = std::chrono::steady_clock::now() - started;
    if (context.observability) {
        // Report the observed TCP result. A caller-side deadline can win
        // after a successful handshake while the completion is in transit;
        // the proxy outcome still reports that timeout below.
        const auto result = !error ? "success" : outcomeName(errorForStopReason());
        context.observability->metrics().recordConnect(context.upstream, result, elapsed);
    }
    phase_deadline_->disarm();
    if (stop_reason_ != ProxyStopReason::None) co_return false;
    if (error) {
        stop_reason_ = ProxyStopReason::InternalError;
        co_return false;
    }
    co_return true;
}

net::Awaitable<UpstreamConnection::WriteResult> ProxySession::sendRequest(const std::string& bytes,
                                                                          bool validate_idle) {
    state_ = ProxyState::SendingRequest;
    armPhase(limits_.response_timeout, ProxyStopReason::ResponseTimeout);
    const auto sent = co_await connection_->write(net::asio::buffer(bytes), validate_idle);
    phase_deadline_->disarm();
    // Cancellation/deadline wins even if the owner just retired an idle
    // socket; never acquire a replacement for a cancelled transaction.
    if (stop_reason_ != ProxyStopReason::None)
        co_return UpstreamConnection::WriteResult{net::asio::error::operation_aborted};
    if (sent.error) stop_reason_ = ProxyStopReason::InternalError;
    co_return sent;
}

net::Awaitable<bool> ProxySession::writeFrame(RequestContext& context, std::string frame) {
    writing_ = true;
    const auto cleanup = runtime::makeScopeExit([this] {
        writing_ = false;
        phase_deadline_->disarm();
    });
    armPhase(limits_.downstream_write_timeout, ProxyStopReason::DownstreamTimeout);
    if (!co_await context.write_downstream(std::move(frame)))
        cancelInExecutor(ProxyStopReason::DownstreamClosed);
    co_return stop_reason_ == ProxyStopReason::None;
}

net::Awaitable<ProxyResult> ProxySession::forwardResponse(RequestContext& context, bool head,
                                                          bool close) {
    parser_.reset(head);
    bool no_body = head;
    std::optional<std::size_t> fixed_length;
    state_ = ProxyState::ReadingResponseHeaders;
    bool write_started = false;
    int sent_status = 0;
    const auto finish = [&](ProxyError error) {
        if (error == ProxyError::None)
            state_ = ProxyState::Complete;
        else if (state_ != ProxyState::Cancelled)
            state_ = ProxyState::Failed;
        HttpResponse response;
        response.already_written = write_started;
        response.abort_stream = write_started && error != ProxyError::None;
        response.close_connection = error != ProxyError::None;
        return ProxyResult{.error = error,
                           .response = std::move(response),
                           .upstream = upstream_,
                           .reusable = error == ProxyError::None && parser_.reusable() &&
                                       input_.readableBytes() == 0,
                           .upstream_status = write_started ? parser_.response().status_code : 0,
                           .sent_status = sent_status};
    };
    try {
        for (;;) {
            if (stop_reason_ != ProxyStopReason::None) co_return finish(errorForStopReason());
            std::string body;
            // Coalesce adjacent chunks from one read only. The frame owns all
            // payload bytes before the downstream write can suspend.
            if (parser_.headerComplete() && input_.readableBytes() != 0)
                body.reserve(input_.readableBytes() +
                             (fixed_length ? 0 : 2 * sizeof(std::size_t) + 4));
            auto parsed = parser_.next(input_, body);
            if (parsed == ResponseParseResult::HeadersReady) {
                const auto& response = parser_.response();
                no_body = head || response.status_code == 204 || response.status_code == 304;
                // The parser also accepts extension status codes and 205 using its
                // usual framing rules. Leave those special cases on the existing path.
                if (response.status_code >= 200 && response.status_code <= 599 &&
                    response.status_code != 205)
                    fixed_length = parser_.fixedBodyLength();
                if (fixed_length) {
                    // Do not forward a length explicitly nominated as hop-by-hop.
                    for (const auto value : response.headers.values("connection")) {
                        if (containsToken(value, "content-length")) {
                            fixed_length.reset();
                            break;
                        }
                    }
                }
                auto header = serializeStreamingHead(response, context.request_id, no_body, close,
                                                     fixed_length);
                write_started = true;
                if (!co_await writeFrame(context, std::move(header)))
                    co_return finish(errorForStopReason());
                sent_status = response.status_code;
                continue;
            }
            while (parsed == ResponseParseResult::BodyReady) parsed = parser_.next(input_, body);
            if (parsed != ResponseParseResult::NeedMore && parsed != ResponseParseResult::Complete)
                co_return finish(parsed == ResponseParseResult::BodyTooLarge
                                     ? ProxyError::UpstreamBodyTooLarge
                                     : ProxyError::UpstreamProtocol);
            if (!body.empty()) {
                auto frame = fixed_length ? std::move(body) : chunkFrame(std::move(body));
                auto* metrics = context.observability ? &context.observability->metrics() : nullptr;
                if (metrics) metrics->addProxyBodyFrame(frame.size());
                const auto accounted = runtime::makeScopeExit([metrics, size = frame.size()] {
                    if (metrics) metrics->removeProxyBodyFrame(size);
                });
                if (!co_await writeFrame(context, std::move(frame)))
                    co_return finish(errorForStopReason());
            }
            if (parsed == ResponseParseResult::Complete) {
                if (!no_body && !fixed_length && !co_await writeFrame(context, "0\r\n\r\n"))
                    co_return finish(errorForStopReason());
                co_return finish(ProxyError::None);
            }
            state_ = parser_.headerComplete() ? ProxyState::ReadingResponseBody
                                              : ProxyState::ReadingResponseHeaders;
            const auto room = limits_.max_buffer_bytes - input_.readableBytes();
            if (room == 0) co_return finish(ProxyError::UpstreamProtocol);
            // prepare() can return the entire writable tail after buffer growth.
            const auto window = std::min(room, limits_.read_chunk_bytes);
            auto writable = input_.prepare(window).first(window);
            armPhase(limits_.response_timeout, ProxyStopReason::ResponseTimeout);
            const auto [error, count] =
                co_await connection_->read(net::asio::buffer(writable.data(), writable.size()));
            phase_deadline_->disarm();
            input_.commit(count);
            if (stop_reason_ != ProxyStopReason::None) co_return finish(errorForStopReason());
            if (error || count == 0) {
                if (error == net::asio::error::eof &&
                    parser_.finishOnEof() == ResponseParseResult::Complete)
                    continue;
                co_return finish(ProxyError::UpstreamTruncated);
            }
        }
    } catch (...) {
        // A router-level error response would corrupt an already-started stream.
        co_return finish(ProxyError::LocalFailure);
    }
}

void ProxySession::cancel(ProxyStopReason reason) {
    auto self = shared_from_this();
    net::asio::dispatch(executor_, [self, reason] { self->cancelInExecutor(reason); });
}
UpstreamLease ProxySession::takeLease() {
    if (!lease_) return {};
    auto lease = std::move(*lease_);
    lease_.reset();
    return lease;
}
ProxyState ProxySession::state() const noexcept {
    return state_;
}
ProxyStopReason ProxySession::stopReason() const noexcept {
    return stop_reason_;
}
void ProxySession::armPhase(std::chrono::milliseconds timeout, ProxyStopReason reason) {
    phase_deadline_->arm(timeout, [weak = weak_from_this(), reason] {
        if (auto self = weak.lock()) self->cancelInExecutor(reason);
    });
}
void ProxySession::disarmTimers() {
    phase_deadline_->disarm();
    total_deadline_->disarm();
}
void ProxySession::cancelInExecutor(ProxyStopReason reason) {
    // A completed transaction may already have returned its transport to the
    // pool. A late cancellation must not close a subsequent user's lease.
    if (state_ == ProxyState::Complete || stop_reason_ != ProxyStopReason::None) return;
    if ((reading_upload_ || writing_) && reason == ProxyStopReason::TotalTimeout)
        reason = ProxyStopReason::DownstreamTimeout;
    stop_reason_ = reason;
    state_ = ProxyState::Cancelled;
    if (lookup_) lookup_->cancel();
    connection_->cancelAndClose();
    if (reading_upload_ && cancel_upload_) cancel_upload_();
    if (writing_ && cancel_write_) cancel_write_();
}
ProxyError ProxySession::errorForStopReason() const noexcept {
    switch (stop_reason_) {
        case ProxyStopReason::DnsTimeout:
            return ProxyError::ConnectTimeout;
        case ProxyStopReason::ConnectTimeout:
            return ProxyError::ConnectTimeout;
        case ProxyStopReason::ResponseTimeout:
        case ProxyStopReason::TotalTimeout:
            return ProxyError::ResponseTimeout;
        case ProxyStopReason::DownstreamTimeout:
            return ProxyError::DownstreamTimeout;
        case ProxyStopReason::DownstreamClosed:
        case ProxyStopReason::ServerShutdown:
            return ProxyError::Cancelled;
        case ProxyStopReason::None:
        case ProxyStopReason::InternalError:
            return state_ == ProxyState::Resolving ? ProxyError::DnsFailure
                                                   : ProxyError::ConnectFailure;
    }
    return ProxyError::ConnectFailure;
}

ReverseProxy::ReverseProxy(net::asio::io_context::executor_type executor,
                           std::vector<UpstreamEndpoint> upstreams, ProxyLimits limits)
    : state_(std::make_shared<State>(executor, std::move(upstreams), std::move(limits))) {
    if (state_->upstreams.empty())
        throw std::invalid_argument("reverse proxy requires an upstream");
    normalizePublicAuthority(state_->limits);
    for (const auto& upstream : state_->upstreams)
        if (upstream.host.empty() || upstream.service.empty())
            throw std::invalid_argument("upstream endpoint requires host and service");
    state_->health = std::make_shared<HealthStateStore>(state_->limits.health_thresholds);
    for (const auto& upstream : state_->upstreams) {
        state_->health->addEndpoint(upstream.host + ":" + upstream.service);
        state_->circuits.push_back(
            std::make_shared<CircuitBreaker>(state_->limits.circuit_breaker));
    }
    if (state_->limits.max_in_flight_requests == 0 ||
        state_->limits.overload_retry_after <= std::chrono::seconds::zero()) {
        throw std::invalid_argument("proxy overload limits must be positive");
    }
}

std::shared_ptr<UpstreamPool> ReverseProxy::State::poolFor(std::size_t index) {
    std::scoped_lock lock(pools_mutex);
    if (stopping) return {};
    if (pools.empty()) pools.resize(upstreams.size());
    if (!pools[index]) {
        pools[index] =
            std::make_shared<UpstreamPool>(base_executor, upstreams[index], pool_creation_limits);
    }
    return pools[index];
}

std::shared_ptr<HealthStateStore> ReverseProxy::health() const noexcept {
    return state_->health;
}

void ReverseProxy::updatePoolCapacity(std::size_t connections, std::size_t idle_connections,
                                      std::function<void()> applied) const {
    if (connections == 0 || idle_connections == 0 || idle_connections > connections)
        throw std::invalid_argument("upstream pool capacity is invalid");
    std::vector<std::shared_ptr<UpstreamPool>> existing;
    {
        std::scoped_lock lock(state_->pools_mutex);
        state_->pool_creation_limits.max_connections = connections;
        state_->pool_creation_limits.max_idle_connections = idle_connections;
        for (const auto& pool : state_->pools)
            if (pool) existing.push_back(pool);
    }
    // A lazily created pool now sees the new pair. Existing pools acknowledge
    // only after application to their strand-owned policy.
    if (existing.empty()) {
        if (applied) applied();
        return;
    }
    auto remaining = std::make_shared<std::atomic<std::size_t>>(existing.size());
    for (const auto& pool : existing) {
        pool->updateCapacity(connections, idle_connections, [remaining, applied] {
            if (remaining->fetch_sub(1) == 1 && applied) applied();
        });
    }
}

void ReverseProxy::stop() const {
    std::vector<std::shared_ptr<UpstreamPool>> pools;
    {
        std::scoped_lock lock(state_->pools_mutex);
        state_->stopping = true;
        pools = state_->pools;
    }
    for (const auto& pool : pools)
        if (pool) pool->stop();
}

net::Awaitable<HttpResponse> ReverseProxy::operator()(RequestContext& context,
                                                      HttpRequest request) const {
    const auto started = std::chrono::steady_clock::now();
    const auto measure = runtime::makeScopeExit([&] {
        if (context.observability) {
            context.observability->metrics().recordProxy(std::chrono::steady_clock::now() -
                                                         started);
        }
    });
    // Validate before allocating an in-flight slot, selecting an endpoint,
    // touching health/circuit state or acquiring a pool/DNS/connect operation.
    if (!matchesPublicAuthority(request, state_->limits.public_authority, context.downstream_tls))
        co_return rejection(context, ProxyError::InvalidAuthority);
    std::size_t observed = state_->in_flight.load(std::memory_order_relaxed);
    while (observed < state_->limits.max_in_flight_requests &&
           !state_->in_flight.compare_exchange_weak(
               observed, observed + 1, std::memory_order_acq_rel, std::memory_order_relaxed)) {
    }
    if (observed >= state_->limits.max_in_flight_requests) {
        auto response = rejection(context, ProxyError::Overloaded);
        response.headers.add("Retry-After",
                             std::to_string(state_->limits.overload_retry_after.count()));
        co_return response;
    }
    struct InFlightRelease {
        std::atomic<std::size_t>& count;
        ~InFlightRelease() {
            count.fetch_sub(1, std::memory_order_release);
        }
    } release{state_->in_flight};

    using Clock = std::chrono::steady_clock;
    const auto deadline = Clock::now() + state_->limits.total_timeout;
    const auto size = state_->upstreams.size();
    const auto start = state_->next.fetch_add(1, std::memory_order_relaxed) % size;
    const bool safe = !context.upload &&
                      (request.method == HttpMethod::Get || request.method == HttpMethod::Head);
    std::optional<ProxyResult> result;
    bool circuit_rejected = false;
    Clock::time_point earliest_retry{};
    // Reserve one round-robin position per client request. Concurrent requests
    // cannot change our traversal or send a retry back to the first endpoint.
    for (std::size_t offset = 0; offset < size; ++offset) {
        const auto index = (start + offset) % size;
        const auto& endpoint = state_->upstreams[index];
        if (result && result->upstream.host == endpoint.host &&
            result->upstream.service == endpoint.service)
            continue;
        if (!state_->health->isHealthy(endpoint.host + ":" + endpoint.service)) continue;
        if (Clock::now() >= deadline) co_return rejection(context, ProxyError::ResponseTimeout);
        const auto generation = state_->circuits[index]->admit();
        if (!generation) {
            const auto circuit = state_->circuits[index]->snapshot();
            circuit_rejected = true;
            if (circuit.state != CircuitState::Closed &&
                (earliest_retry == Clock::time_point{} || circuit.retry_at < earliest_retry))
                earliest_retry = circuit.retry_at;
            continue;
        }
        const bool can_retry = safe && !result && offset + 1 < size;
        result = co_await tryEndpoint(context, request, index, *generation, deadline);
        if (!can_retry || result->response.already_written || !retryable(result->error) ||
            Clock::now() >= deadline)
            break;
    }
    // If every backup is unavailable, preserve the original transport error.
    if (!result) {
        if (circuit_rejected) {
            auto response = rejection(context, ProxyError::CircuitOpen);
            const auto now = std::chrono::steady_clock::now();
            const auto wait = earliest_retry > now ? earliest_retry - now
                                                   : decltype(earliest_retry - now)::zero();
            const auto seconds =
                std::max<std::int64_t>(1, std::chrono::duration_cast<std::chrono::seconds>(
                                              wait + std::chrono::milliseconds(999))
                                              .count());
            response.headers.add("Retry-After", std::to_string(seconds));
            co_return response;
        }
        co_return rejection(context, ProxyError::NoHealthyUpstream);
    }
    co_return std::move(result->response);
}

net::Awaitable<ProxyResult> ReverseProxy::tryEndpoint(
    RequestContext& context, const HttpRequest& request, std::size_t index,
    std::uint64_t generation, std::chrono::steady_clock::time_point deadline) const {
    const auto& endpoint = state_->upstreams[index];
    const auto& breaker = state_->circuits[index];
    auto outcome = CircuitBreaker::Outcome::Neutral;
    bool settled = false;
    const auto release_probe = runtime::makeScopeExit([&] {
        if (!settled) breaker->settle(generation, CircuitBreaker::Outcome::Neutral);
    });
    context.upstream = endpoint.host + ":" + endpoint.service;
    const auto pool = state_->poolFor(index);
    net::ErrorCode acquire_error;
    UpstreamLease lease;
    if (pool)
        lease = co_await pool->asyncAcquireUntil(
            deadline, context.observability,
            net::asio::redirect_error(net::use_awaitable, acquire_error));
    const bool expired = std::chrono::steady_clock::now() >= deadline;
    if (expired || acquire_error || !lease.valid()) {
        if (lease.valid()) pool->discard(std::move(lease), DiscardReason::Timeout);
        const auto error = expired ? ProxyError::ResponseTimeout : ProxyError::Overloaded;
        auto response = rejection(context, error);
        if (!expired)
            response.headers.add("Retry-After",
                                 std::to_string(state_->limits.overload_retry_after.count()));
        co_return ProxyResult{
            .error = error, .response = std::move(response), .upstream = endpoint};
    }
    auto session = std::make_shared<ProxySession>(context.executor, state_->base_executor, endpoint,
                                                  state_->limits, std::move(lease));
    if (context.set_current_proxy) context.set_current_proxy(session);
    auto result = co_await session->forwardUntil(context, request, deadline);
    if (context.set_current_proxy) context.set_current_proxy({});
    auto returned_lease = session->takeLease();
    if (returned_lease.valid()) {
        if (result.error == ProxyError::None && result.reusable) {
            pool->releaseReusable(std::move(returned_lease));
        } else {
            const auto reason = result.error == ProxyError::Cancelled ? DiscardReason::Cancelled
                                : (result.error == ProxyError::ConnectTimeout ||
                                   result.error == ProxyError::ResponseTimeout ||
                                   result.error == ProxyError::DownstreamTimeout)
                                    ? DiscardReason::Timeout
                                    : DiscardReason::ProtocolError;
            pool->discard(std::move(returned_lease), reason);
        }
    }
    context.proxy_outcome = outcomeName(result.error);
    if (result.error != ProxyError::DownstreamTimeout && result.error != ProxyError::Cancelled &&
        result.error != ProxyError::UnsupportedRequest &&
        result.error != ProxyError::InvalidAuthority && result.error != ProxyError::InvalidUpload &&
        result.error != ProxyError::LocalFailure) {
        const bool failed =
            result.error != ProxyError::None ||
            (state_->limits.count_5xx_as_health_failure && result.upstream_status / 100 == 5);
        outcome = failed ? CircuitBreaker::Outcome::Failure : CircuitBreaker::Outcome::Success;
        if (failed)
            state_->health->recordFailure(context.upstream);
        else
            state_->health->recordSuccess(context.upstream);
    }
    breaker->settle(generation, outcome);
    settled = true;
    if (context.observability) {
        const auto state = breaker->state();
        context.observability->metrics().setCircuitState(
            context.upstream, state == CircuitState::Closed ? "closed"
                              : state == CircuitState::Open ? "open"
                                                            : "half_open");
        context.observability->metrics().recordUpstream(
            context.upstream, result.error == ProxyError::None ? "success" : context.proxy_outcome);
    }
    if (result.response.already_written)
        result.response.status_code = result.sent_status;
    else if (result.error != ProxyError::None && result.error != ProxyError::InvalidUpload)
        result.response = makeProxyErrorResponse(result.error);
    co_return result;
}

}  // namespace pulsegate::http
