#include "pulsegate/http/http_response_parser.h"

#include <algorithm>
#include <charconv>
#include <limits>
#include <stdexcept>

namespace pulsegate::http {
namespace {

constexpr std::size_t kAbsoluteHeaderLimit = 64 * 1024;
constexpr std::size_t kAbsoluteBodyLimit = 16 * 1024 * 1024;

std::string_view trim(std::string_view value) noexcept {
    while (!value.empty() && (value.front() == ' ' || value.front() == '\t'))
        value.remove_prefix(1);
    while (!value.empty() && (value.back() == ' ' || value.back() == '\t')) value.remove_suffix(1);
    return value;
}

bool noBodyStatus(int status) noexcept {
    return status / 100 == 1 || status == 204 || status == 304;
}

}  // namespace

HttpResponseParser::HttpResponseParser(HttpResponseParserLimits limits, bool head_request)
    : limits_(limits), head_request_(head_request) {
    if (limits_.max_status_line_bytes == 0 || limits_.max_header_bytes == 0 ||
        limits_.max_header_count == 0 || limits_.max_body_bytes == 0 ||
        limits_.max_header_bytes > kAbsoluteHeaderLimit ||
        limits_.max_body_bytes > kAbsoluteBodyLimit) {
        throw std::invalid_argument("HTTP response parser limits are outside safe bounds");
    }
}

ResponseParseResult HttpResponseParser::parse(net::Buffer& input) {
    for (;;) {
        const auto result = next(input, response_.body);
        if (result != ResponseParseResult::HeadersReady && result != ResponseParseResult::BodyReady)
            return result;
    }
}

ResponseParseResult HttpResponseParser::next(net::Buffer& input, std::string& body) {
    for (;;) {
        if (state_ == ResponseParseState::Complete) return ResponseParseResult::Complete;
        if (state_ == ResponseParseState::Error) return error_result_;
        if (state_ == ResponseParseState::FixedBody || state_ == ResponseParseState::ChunkBody ||
            state_ == ResponseParseState::EofBody) {
            auto count = input.readableBytes();
            if (count == 0) return ResponseParseResult::NeedMore;
            if (state_ == ResponseParseState::FixedBody)
                count = std::min(count, *fixed_body_length_ - decoded_bytes_);
            if (state_ == ResponseParseState::ChunkBody) count = std::min(count, chunk_bytes_);
            if (count > limits_.max_body_bytes - decoded_bytes_)
                return fail(ResponseParseResult::BodyTooLarge);
            body.append(input.data(), count);
            input.consume(count);
            decoded_bytes_ += count;
            if (state_ == ResponseParseState::FixedBody && decoded_bytes_ == *fixed_body_length_)
                state_ = ResponseParseState::Complete;
            if (state_ == ResponseParseState::ChunkBody) {
                chunk_bytes_ -= count;
                if (chunk_bytes_ == 0) state_ = ResponseParseState::ChunkEnd;
            }
            return ResponseParseResult::BodyReady;
        }
        if (state_ == ResponseParseState::ChunkEnd) {
            if (input.readableBytes() < 2) return ResponseParseResult::NeedMore;
            if (!input.readableView().starts_with("\r\n"))
                return fail(ResponseParseResult::BadResponse);
            input.consume(2);
            state_ = ResponseParseState::ChunkSize;
            continue;
        }

        const char* crlf = input.findCrlf();
        if (state_ == ResponseParseState::ChunkSize &&
            (crlf ? static_cast<std::size_t>(crlf - input.data()) + 2 : input.readableBytes()) >
                limits_.max_header_bytes)
            return fail(ResponseParseResult::HeaderTooLarge);
        if (crlf == nullptr) {
            if ((state_ == ResponseParseState::StatusLine &&
                 input.readableBytes() > limits_.max_status_line_bytes) ||
                ((state_ == ResponseParseState::Headers ||
                  state_ == ResponseParseState::Trailers) &&
                 header_bytes_ + input.readableBytes() > limits_.max_header_bytes))
                return fail(ResponseParseResult::HeaderTooLarge);
            return ResponseParseResult::NeedMore;
        }
        const auto line_size = static_cast<std::size_t>(crlf - input.data());
        const auto line = input.readableView().substr(0, line_size);
        input.consume(line_size + 2);
        if (state_ == ResponseParseState::StatusLine) {
            if (line_size > limits_.max_status_line_bytes)
                return fail(ResponseParseResult::HeaderTooLarge);
            const auto result = parseStatusLine(line);
            if (result != ResponseParseResult::Complete) return fail(result);
            state_ = ResponseParseState::Headers;
            header_bytes_ = line_size + 2;
            continue;
        }
        if (state_ == ResponseParseState::ChunkSize) {
            const auto extension = line.find(';');
            auto value = line.substr(0, extension);
            if (value.empty() || value.size() > 16) return fail(ResponseParseResult::BadResponse);
            std::size_t parsed{};
            const auto [end, error] =
                std::from_chars(value.data(), value.data() + value.size(), parsed, 16);
            if (error != std::errc{} || end != value.data() + value.size())
                return fail(ResponseParseResult::BadResponse);
            if (parsed > limits_.max_body_bytes - decoded_bytes_)
                return fail(ResponseParseResult::BodyTooLarge);
            chunk_bytes_ = parsed;
            state_ = parsed == 0 ? ResponseParseState::Trailers : ResponseParseState::ChunkBody;
            continue;
        }
        header_bytes_ += line_size + 2;
        if (header_bytes_ > limits_.max_header_bytes)
            return fail(ResponseParseResult::HeaderTooLarge);
        if (state_ == ResponseParseState::Trailers) {
            if (line.empty()) {
                state_ = ResponseParseState::Complete;
                return ResponseParseResult::Complete;
            }
            if (!isValidHeaderName(line.substr(0, line.find(':'))))
                return fail(ResponseParseResult::BadResponse);
            continue;
        }
        if (line.empty()) {
            const auto result = finishHeaders();
            if (result != ResponseParseResult::Complete) return fail(result);
            if (state_ == ResponseParseState::StatusLine) continue;
            return ResponseParseResult::HeadersReady;
        }
        const auto result = parseHeader(line);
        if (result != ResponseParseResult::Complete) return fail(result);
    }
}

ResponseParseResult HttpResponseParser::finishOnEof() {
    if (state_ == ResponseParseState::EofBody) {
        state_ = ResponseParseState::Complete;
        return ResponseParseResult::Complete;
    }
    if (state_ == ResponseParseState::Complete) return ResponseParseResult::Complete;
    return fail(ResponseParseResult::PrematureEof);
}

bool HttpResponseParser::headerComplete() const noexcept {
    return state_ != ResponseParseState::StatusLine && state_ != ResponseParseState::Headers &&
           state_ != ResponseParseState::Error;
}
bool HttpResponseParser::messageComplete() const noexcept {
    return state_ == ResponseParseState::Complete;
}
bool HttpResponseParser::reusable() const noexcept {
    return messageComplete() && persistent_ && !eof_delimited_ && !response_.close_connection;
}
std::optional<std::size_t> HttpResponseParser::fixedBodyLength() const noexcept {
    return fixed_body_length_;
}
bool HttpResponseParser::chunked() const noexcept {
    return chunked_;
}
const HttpResponse& HttpResponseParser::response() const noexcept {
    return response_;
}
ResponseParseState HttpResponseParser::state() const noexcept {
    return state_;
}

HttpResponse HttpResponseParser::takeResponse() {
    if (!messageComplete()) throw std::logic_error("cannot take an incomplete HTTP response");
    return std::move(response_);
}

void HttpResponseParser::reset(bool head_request) {
    state_ = ResponseParseState::StatusLine;
    response_ = {};
    decoded_bytes_ = 0;
    fixed_body_length_.reset();
    chunk_bytes_ = 0;
    header_bytes_ = 0;
    header_count_ = 0;
    head_request_ = head_request;
    chunked_ = false;
    persistent_ = false;
    eof_delimited_ = false;
    error_result_ = ResponseParseResult::BadResponse;
}

ResponseParseResult HttpResponseParser::parseStatusLine(std::string_view line) {
    persistent_ = line.starts_with("HTTP/1.1 ");
    if (!persistent_ && !line.starts_with("HTTP/1.0 ")) return ResponseParseResult::BadResponse;
    const auto first = line.find(' ');
    if (first == std::string_view::npos || line.size() < first + 5)
        return ResponseParseResult::BadResponse;
    int status{};
    const auto status_text = line.substr(first + 1, 3);
    const auto [end, error] =
        std::from_chars(status_text.data(), status_text.data() + status_text.size(), status);
    if (error != std::errc{} || end != status_text.data() + status_text.size() ||
        line[first + 4] != ' ')
        return ResponseParseResult::BadResponse;
    response_.status_code = status;
    response_.reason = std::string(line.substr(first + 5));
    return response_.reason.empty() || !isValidHeaderValue(response_.reason)
               ? ResponseParseResult::BadResponse
               : ResponseParseResult::Complete;
}

ResponseParseResult HttpResponseParser::parseHeader(std::string_view line) {
    if (++header_count_ > limits_.max_header_count) return ResponseParseResult::HeaderTooLarge;
    const auto colon = line.find(':');
    if (colon == std::string_view::npos) return ResponseParseResult::BadResponse;
    const auto name = line.substr(0, colon);
    const auto value = trim(line.substr(colon + 1));
    if (!isValidHeaderName(name) || !isValidHeaderValue(value))
        return ResponseParseResult::BadResponse;
    response_.headers.add(std::string(name), std::string(value));
    return ResponseParseResult::Complete;
}

ResponseParseResult HttpResponseParser::finishHeaders() {
    const auto transfers = response_.headers.values("transfer-encoding");
    const auto lengths = response_.headers.values("content-length");
    if (!transfers.empty() && !lengths.empty()) return ResponseParseResult::BadResponse;
    if (transfers.size() > 1 ||
        (!transfers.empty() && !containsToken(transfers.front(), "chunked")))
        return ResponseParseResult::UnsupportedTransferEncoding;
    // 100/102/103 are informational responses before the actual final
    // response. 101 would switch protocols, which this HTTP proxy rejects.
    if (response_.status_code / 100 == 1 && response_.status_code != 101) {
        response_ = {};
        fixed_body_length_.reset();
        header_count_ = 0;
        header_bytes_ = 0;
        state_ = ResponseParseState::StatusLine;
        return ResponseParseResult::Complete;
    }
    if (response_.status_code == 101) {
        return ResponseParseResult::UnsupportedTransferEncoding;
    }
    // Connection options apply only to this hop. A close token overrides
    // keep-alive even when they occur in different fields.
    for (const auto value : response_.headers.values("connection")) {
        if (containsToken(value, "close")) {
            persistent_ = false;
            break;
        }
        if (containsToken(value, "keep-alive")) persistent_ = true;
    }
    if (head_request_ || noBodyStatus(response_.status_code)) {
        state_ = ResponseParseState::Complete;
        return ResponseParseResult::Complete;
    }
    if (!transfers.empty()) {
        chunked_ = true;
        state_ = ResponseParseState::ChunkSize;
        return ResponseParseResult::Complete;
    }
    if (lengths.empty()) {
        eof_delimited_ = true;
        response_.close_connection = true;
        state_ = ResponseParseState::EofBody;
        return ResponseParseResult::Complete;
    }
    if (lengths.size() != 1 || lengths.front().empty()) return ResponseParseResult::BadResponse;
    std::size_t length{};
    const auto value = lengths.front();
    const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), length);
    if (error != std::errc{} || end != value.data() + value.size())
        return ResponseParseResult::BadResponse;
    if (length > limits_.max_body_bytes) return ResponseParseResult::BodyTooLarge;
    fixed_body_length_ = length;
    state_ = length == 0 ? ResponseParseState::Complete : ResponseParseState::FixedBody;
    return ResponseParseResult::Complete;
}

ResponseParseResult HttpResponseParser::fail(ResponseParseResult result) {
    state_ = ResponseParseState::Error;
    error_result_ = result;
    return result;
}

}  // namespace pulsegate::http
