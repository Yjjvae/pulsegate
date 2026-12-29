#include "pulsegate/http/http_parser.h"

#include <algorithm>
#include <charconv>
#include <limits>
#include <stdexcept>
#include <string_view>

namespace pulsegate::http {
namespace {

constexpr std::size_t kAbsoluteRequestLineLimit = 16 * 1024;
constexpr std::size_t kAbsoluteHeaderCountLimit = 256;

std::string_view trimOptionalWhitespace(std::string_view value) noexcept {
    while (!value.empty() && (value.front() == ' ' || value.front() == '\t')) {
        value.remove_prefix(1);
    }
    while (!value.empty() && (value.back() == ' ' || value.back() == '\t')) {
        value.remove_suffix(1);
    }
    return value;
}

bool isRequestTargetValid(std::string_view target) noexcept {
    return !target.empty() && std::none_of(target.begin(), target.end(), [](char character) {
        const auto value = static_cast<unsigned char>(character);
        return value <= 0x20U || value == 0x7FU;
    });
}

bool isMethodTokenValid(std::string_view method) noexcept {
    return isValidHeaderName(method);
}

// RFC 9112 section 7.1.1. Unknown extensions are consumed, never forwarded.
bool validExtensions(std::string_view input) {
    auto ws = [&] {
        while (!input.empty() && (input.front() == ' ' || input.front() == '\t'))
            input.remove_prefix(1);
    };
    auto token = [&] {
        const auto start = input.size();
        while (!input.empty() && isValidHeaderName(input.substr(0, 1))) input.remove_prefix(1);
        return input.size() != start;
    };
    while (!input.empty()) {
        ws();
        if (input.empty() || input.front() != ';') return false;
        input.remove_prefix(1);
        ws();
        if (!token()) return false;
        auto after_name = input;
        ws();
        if (input.empty() || input.front() != '=') {
            input = after_name;
            continue;
        }
        input.remove_prefix(1);
        ws();
        if (input.empty()) return false;
        if (input.front() != '"') {
            if (!token()) return false;
            continue;
        }
        input.remove_prefix(1);
        bool closed = false;
        while (!input.empty()) {
            auto c = static_cast<unsigned char>(input.front());
            input.remove_prefix(1);
            if (c == '"') {
                closed = true;
                break;
            }
            if (c == '\\') {
                if (input.empty()) return false;
                c = static_cast<unsigned char>(input.front());
                input.remove_prefix(1);
            }
            if ((c < 0x20U && c != '\t') || c == 0x7fU) return false;
        }
        if (!closed) return false;
    }
    return true;
}

bool validDiscardedTrailer(std::string_view line) {
    const auto colon = line.find(':');
    if (colon == std::string_view::npos || !isValidHeaderName(line.substr(0, colon))) return false;
    const auto name = normalizeHeaderName(line.substr(0, colon));
    if (name == "host" || name == "content-length" || name == "transfer-encoding" ||
        name == "connection" || name == "trailer")
        return false;
    return std::none_of(line.begin() + static_cast<std::ptrdiff_t>(colon + 1), line.end(),
                        [](char c) {
                            const auto n = static_cast<unsigned char>(c);
                            return (n < 0x20U && n != '\t') || n == 0x7fU;
                        });
}

}  // namespace

HttpParser::HttpParser(HttpParserLimits limits) : limits_(limits) {
    if (limits_.max_request_line_bytes == 0 || limits_.max_header_bytes == 0 ||
        limits_.max_header_count == 0 || limits_.max_header_line_bytes == 0 ||
        limits_.max_body_bytes == 0 || limits_.max_request_line_bytes > kAbsoluteRequestLineLimit ||
        limits_.max_header_bytes > HttpParserLimits::kAbsoluteHeaderLimit ||
        limits_.max_header_count > kAbsoluteHeaderCountLimit ||
        limits_.max_body_bytes > HttpParserLimits::kAbsoluteBodyLimit) {
        throw std::invalid_argument("HTTP parser limits are outside safe bounds");
    }
}

ParseResult HttpParser::parse(net::Buffer& input) {
    for (;;) {
        const auto result = next(input, request_.body, limits_.max_body_bytes);
        if (result == ParseResult::HeadersReady || result == ParseResult::BodyReady) continue;
        if (result == ParseResult::Complete && chunked_)
            request_.headers.set("Content-Length", std::to_string(decoded_bytes_));
        return result;
    }
}

bool HttpParser::readingBody() const noexcept {
    return state_ == ParseState::Body || state_ == ParseState::ChunkSize ||
           state_ == ParseState::ChunkData || state_ == ParseState::ChunkEnd ||
           state_ == ParseState::Trailers;
}

ParseResult HttpParser::next(net::Buffer& input, std::string& body, std::size_t max_piece) {
    if (max_piece == 0) throw std::invalid_argument("body slice must be nonzero");
    for (;;) {
        if (state_ == ParseState::Complete) return ParseResult::Complete;
        if (state_ == ParseState::Error) return error_result_;
        if (state_ == ParseState::Body || state_ == ParseState::ChunkData) {
            if (input.readableBytes() == 0) return ParseResult::NeedMore;
            const auto remaining = state_ == ParseState::Body
                                       ? expected_body_bytes_ - decoded_bytes_
                                       : chunk_remaining_;
            const auto n = std::min({remaining, input.readableBytes(), max_piece});
            body.append(input.data(), n);
            input.consume(n);
            decoded_bytes_ += n;
            if (state_ == ParseState::Body && decoded_bytes_ == expected_body_bytes_)
                state_ = ParseState::Complete;
            if (state_ == ParseState::ChunkData && (chunk_remaining_ -= n) == 0)
                state_ = ParseState::ChunkEnd;
            return ParseResult::BodyReady;
        }
        if (state_ == ParseState::ChunkEnd) {
            if (input.readableBytes() < 2) return ParseResult::NeedMore;
            if (!input.readableView().starts_with("\r\n")) return fail(ParseResult::BadRequest);
            input.consume(2);
            state_ = ParseState::ChunkSize;
            continue;
        }

        const auto* crlf = input.findCrlf();
        const auto n = crlf ? static_cast<std::size_t>(crlf - input.data()) : input.readableBytes();
        // With no CRLF yet, the trailing CR may turn out to be the terminator.
        const auto chars = !crlf && n && input.data()[n - 1] == '\r' ? n - 1 : n;
        const auto limit = state_ == ParseState::RequestLine ? limits_.max_request_line_bytes
                                                             : limits_.max_header_line_bytes;
        if (chars > std::min(limit, limits_.max_header_bytes))
            return fail(ParseResult::HeaderTooLarge);
        if (state_ != ParseState::ChunkSize &&
            (n > limits_.max_header_bytes - header_bytes_ ||
             (crlf && n + 2 > limits_.max_header_bytes - header_bytes_)))
            return fail(ParseResult::HeaderTooLarge);
        if (!crlf) return ParseResult::NeedMore;
        const auto line = input.readableView().substr(0, n);
        if (state_ == ParseState::ChunkSize) {
            const auto end_size = line.find_first_not_of("0123456789abcdefABCDEF");
            const auto digits = line.substr(0, end_size);
            if (digits.empty() || !validExtensions(line.substr(digits.size())))
                return fail(ParseResult::BadRequest);
            // Endlessly small chunks have bounded overhead (each carries >=1 byte).
            // Count extensions and excess leading zeroes against a separate budget.
            const auto excess =
                line.size() - std::min<std::size_t>(digits.size(), sizeof(std::size_t) * 2);
            if (excess > limits_.max_header_bytes - chunk_metadata_bytes_)
                return fail(ParseResult::HeaderTooLarge);
            chunk_metadata_bytes_ += excess;
            std::size_t size{};
            const auto result =
                std::from_chars(digits.data(), digits.data() + digits.size(), size, 16);
            if (result.ec != std::errc{} || size > limits_.max_body_bytes - decoded_bytes_)
                return fail(ParseResult::BodyTooLarge);
            input.consume(n + 2);
            chunk_remaining_ = size;
            state_ = size ? ParseState::ChunkData : ParseState::Trailers;
            continue;
        }

        header_bytes_ += n + 2;
        if (state_ == ParseState::RequestLine) {
            const auto result = parseRequestLine(line);
            if (result != ParseResult::Complete) return fail(result);
            input.consume(n + 2);
            state_ = ParseState::Headers;
        } else if (state_ == ParseState::Trailers) {
            if (!line.empty()) {
                if (++header_count_ > limits_.max_header_count)
                    return fail(ParseResult::HeaderTooLarge);
                if (!validDiscardedTrailer(line)) return fail(ParseResult::BadRequest);
            } else {
                state_ = ParseState::Complete;
            }
            input.consume(n + 2);
        } else if (line.empty()) {
            input.consume(2);
            const auto result = finishHeaders();
            if (result != ParseResult::Complete) return fail(result);
            state_ = chunked_               ? ParseState::ChunkSize
                     : expected_body_bytes_ ? ParseState::Body
                                            : ParseState::Complete;
            return ParseResult::HeadersReady;
        } else {
            const auto result = parseHeader(line);
            if (result != ParseResult::Complete) return fail(result);
            input.consume(n + 2);
        }
    }
}

const HttpRequest& HttpParser::request() const noexcept {
    return request_;
}

ParseState HttpParser::state() const noexcept {
    return state_;
}

HttpRequest HttpParser::takeRequest() {
    if (state_ != ParseState::Complete) {
        throw std::logic_error("cannot take an incomplete HTTP request");
    }
    return std::move(request_);
}

HttpRequest HttpParser::takeHeaders() {
    if (!readingBody()) throw std::logic_error("request body is not pending");
    return std::move(request_);
}

void HttpParser::reset() {
    state_ = ParseState::RequestLine;
    request_ = {};
    expected_body_bytes_ = decoded_bytes_ = chunk_remaining_ = chunk_metadata_bytes_ = 0;
    chunked_ = false;
    expect_continue_ = false;
    header_bytes_ = 0;
    header_count_ = 0;
    error_result_ = ParseResult::BadRequest;
}

ParseResult HttpParser::parseRequestLine(std::string_view line) {
    const auto first_space = line.find(' ');
    if (first_space == std::string_view::npos) {
        return ParseResult::BadRequest;
    }
    const auto second_space = line.find(' ', first_space + 1);
    if (second_space == std::string_view::npos ||
        line.find(' ', second_space + 1) != std::string_view::npos) {
        return ParseResult::BadRequest;
    }

    const auto method = line.substr(0, first_space);
    const auto target = line.substr(first_space + 1, second_space - first_space - 1);
    const auto version = line.substr(second_space + 1);
    if (!isMethodTokenValid(method) || !isRequestTargetValid(target)) {
        return ParseResult::BadRequest;
    }
    if (version != "HTTP/1.1" && version != "HTTP/1.0") {
        return ParseResult::BadRequest;
    }

    request_.method = parseHttpMethod(method);
    request_.target = target;
    request_.version_major = 1;
    request_.version_minor = version.back() - '0';
    return ParseResult::Complete;
}

ParseResult HttpParser::parseHeader(std::string_view line) {
    if (++header_count_ > limits_.max_header_count) {
        return ParseResult::HeaderTooLarge;
    }
    const auto colon = line.find(':');
    if (colon == std::string_view::npos) {
        return ParseResult::BadRequest;
    }

    const auto name = line.substr(0, colon);
    const auto value = trimOptionalWhitespace(line.substr(colon + 1));
    if (!isValidHeaderName(name) || !isValidHeaderValue(value)) {
        return ParseResult::BadRequest;
    }
    request_.headers.add(std::string(name), std::string(value));
    return ParseResult::Complete;
}

ParseResult HttpParser::finishHeaders() {
    // Never combine duplicate Host fields into one authority.
    std::size_t host_count = 0;
    bool empty_host = false;
    for (const auto& header : request_.headers.entries()) {
        if (header.name == "host") {
            ++host_count;
            empty_host = header.value.empty();
        }
    }
    if (host_count > 1 || (request_.version_major == 1 && request_.version_minor == 1 &&
                           (host_count == 0 || empty_host))) {
        return ParseResult::BadRequest;
    }
    const auto expects = request_.headers.values("expect");
    if (!expects.empty()) {
        if (expects.size() != 1 || normalizeHeaderName(expects.front()) != "100-continue")
            return ParseResult::ExpectationFailed;
        expect_continue_ = request_.version_minor == 1;
        // The gateway handles this hop's expectation; never forward it upstream.
        request_.headers.erase("expect");
    }
    const auto transfers = request_.headers.values("transfer-encoding");
    if (!transfers.empty()) {
        if (request_.version_minor != 1 || request_.headers.contains("content-length"))
            return ParseResult::BadRequest;
        // Never infer framing from a token contained somewhere in a list.
        bool seen_chunked = false;
        bool unsupported = false;
        for (auto field : transfers) {
            for (;;) {
                const auto comma = field.find(',');
                const auto coding = trimOptionalWhitespace(field.substr(0, comma));
                if (!isValidHeaderName(coding) || seen_chunked) return ParseResult::BadRequest;
                seen_chunked = normalizeHeaderName(coding) == "chunked";
                unsupported |= !seen_chunked;
                if (comma == std::string_view::npos) break;
                field.remove_prefix(comma + 1);
            }
        }
        if (!seen_chunked) return ParseResult::BadRequest;
        if (unsupported) return ParseResult::UnsupportedTransferEncoding;
        chunked_ = true;
        // Recipients consume decoded bytes; the upstream hop constructs its own framing.
        request_.headers.erase("transfer-encoding");
        request_.headers.erase("trailer");
        return ParseResult::Complete;
    }

    const auto content_lengths = request_.headers.values("content-length");
    if (content_lengths.empty()) {
        expected_body_bytes_ = 0;
        return ParseResult::Complete;
    }
    if (content_lengths.size() != 1) {
        return ParseResult::BadRequest;
    }

    const auto value = content_lengths.front();
    if (value.empty()) {
        return ParseResult::BadRequest;
    }
    std::size_t parsed = 0;
    const auto [end, error] = std::from_chars(value.data(), value.data() + value.size(), parsed);
    if (error != std::errc{} || end != value.data() + value.size()) {
        return ParseResult::BadRequest;
    }
    if (parsed > limits_.max_body_bytes) {
        return ParseResult::BodyTooLarge;
    }
    expected_body_bytes_ = parsed;
    return ParseResult::Complete;
}

ParseResult HttpParser::fail(ParseResult result) {
    state_ = ParseState::Error;
    error_result_ = result;
    return result;
}

}  // namespace pulsegate::http
