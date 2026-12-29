#pragma once

#include <cstddef>

#include "pulsegate/http/http_request.h"
#include "pulsegate/net/buffer.h"

namespace pulsegate::http {

struct HttpParserLimits {
    static constexpr std::size_t kAbsoluteHeaderLimit = 64 * 1024;
    static constexpr std::size_t kAbsoluteBodyLimit = 16 * 1024 * 1024;

    std::size_t max_request_line_bytes{8192};
    std::size_t max_header_bytes{16 * 1024};
    std::size_t max_header_count{100};
    std::size_t max_header_line_bytes{8192};
    std::size_t max_body_bytes{1024 * 1024};
};

enum class ParseState {
    RequestLine,
    Headers,
    Body,
    ChunkSize,
    ChunkData,
    ChunkEnd,
    Trailers,
    Complete,
    Error
};

enum class ParseResult {
    NeedMore,
    HeadersReady,
    BodyReady,
    Complete,
    BadRequest,
    HeaderTooLarge,
    BodyTooLarge,
    UnsupportedTransferEncoding,
    ExpectationFailed
};

class HttpParser {
   public:
    explicit HttpParser(HttpParserLimits limits = {});

    // next() yields validated headers once, then decoded body slices of at most
    // max_piece bytes. No transport ownership and no read ahead past this message.
    ParseResult next(net::Buffer& input, std::string& body, std::size_t max_piece);
    // Buffered adapter for local handlers and existing consumers.
    ParseResult parse(net::Buffer& input);
    [[nodiscard]] bool readingBody() const noexcept;
    [[nodiscard]] bool chunked() const noexcept {
        return chunked_;
    }
    [[nodiscard]] std::size_t fixedLength() const noexcept {
        return expected_body_bytes_;
    }
    [[nodiscard]] std::size_t decodedBytes() const noexcept {
        return decoded_bytes_;
    }

    [[nodiscard]] const HttpRequest& request() const noexcept;
    [[nodiscard]] ParseState state() const noexcept;
    HttpRequest takeRequest();
    // Only after HeadersReady when a nonempty/unknown body is pending.
    HttpRequest takeHeaders();
    [[nodiscard]] bool expectsContinue() const noexcept {
        return expect_continue_;
    }
    void reset();

   private:
    ParseResult parseRequestLine(std::string_view line);
    ParseResult parseHeader(std::string_view line);
    ParseResult finishHeaders();
    ParseResult fail(ParseResult result);

    HttpParserLimits limits_;
    ParseState state_{ParseState::RequestLine};
    HttpRequest request_;
    std::size_t expected_body_bytes_{0};
    std::size_t decoded_bytes_{0};
    std::size_t chunk_remaining_{0};
    std::size_t chunk_metadata_bytes_{0};
    bool chunked_{false};
    bool expect_continue_{false};
    std::size_t header_bytes_{0};
    std::size_t header_count_{0};
    ParseResult error_result_{ParseResult::BadRequest};
};

}  // namespace pulsegate::http
