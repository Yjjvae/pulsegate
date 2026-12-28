#pragma once

#include <cstddef>
#include <optional>

#include "pulsegate/http/http_response.h"
#include "pulsegate/net/buffer.h"

namespace pulsegate::http {

struct HttpResponseParserLimits {
    std::size_t max_status_line_bytes{8192};
    std::size_t max_header_bytes{16 * 1024};
    std::size_t max_header_count{100};
    std::size_t max_body_bytes{1024 * 1024};
};

enum class ResponseParseState {
    StatusLine,
    Headers,
    FixedBody,
    ChunkSize,
    ChunkBody,
    ChunkEnd,
    Trailers,
    EofBody,
    Complete,
    Error
};

enum class ResponseParseResult {
    NeedMore,
    HeadersReady,
    BodyReady,
    Complete,
    BadResponse,
    HeaderTooLarge,
    BodyTooLarge,
    UnsupportedTransferEncoding,
    PrematureEof
};

class HttpResponseParser {
   public:
    explicit HttpResponseParser(HttpResponseParserLimits limits = {}, bool head_request = false);

    // Each event consumes input. BodyReady appends decoded bytes to caller-owned
    // storage. Drain events until NeedMore before reading again or reporting EOF.
    ResponseParseResult next(net::Buffer& input, std::string& body);
    // Compatibility adapter for consumers that explicitly need a complete body.
    ResponseParseResult parse(net::Buffer& input);
    // Call only after the upstream socket has reported EOF. EOF can delimit a
    // response body only when neither Content-Length nor chunked was supplied.
    ResponseParseResult finishOnEof();
    [[nodiscard]] bool headerComplete() const noexcept;
    [[nodiscard]] bool messageComplete() const noexcept;
    [[nodiscard]] bool reusable() const noexcept;
    // Body framing, not representation metadata from a HEAD/304 response.
    // Engaged (also for zero) only after validating a single fixed length.
    [[nodiscard]] std::optional<std::size_t> fixedBodyLength() const noexcept;
    [[nodiscard]] bool chunked() const noexcept;
    [[nodiscard]] const HttpResponse& response() const noexcept;
    [[nodiscard]] ResponseParseState state() const noexcept;
    HttpResponse takeResponse();
    void reset(bool head_request = false);

   private:
    ResponseParseResult parseStatusLine(std::string_view line);
    ResponseParseResult parseHeader(std::string_view line);
    ResponseParseResult finishHeaders();
    ResponseParseResult fail(ResponseParseResult result);

    HttpResponseParserLimits limits_;
    ResponseParseState state_{ResponseParseState::StatusLine};
    HttpResponse response_;
    std::size_t decoded_bytes_{0};
    std::optional<std::size_t> fixed_body_length_;
    std::size_t chunk_bytes_{0};
    std::size_t header_bytes_{0};
    std::size_t header_count_{0};
    bool head_request_{false};
    bool chunked_{false};
    bool persistent_{false};
    bool eof_delimited_{false};
    ResponseParseResult error_result_{ResponseParseResult::BadResponse};
};

}  // namespace pulsegate::http
