#include "pulsegate/http/http_response.h"

#include <stdexcept>

#include "pulsegate/http/http_parser.h"

namespace pulsegate::http {

std::string HttpResponse::serialize(bool head_request) const {
    if (status_code < 100 || status_code > 999 || reason.empty() || !isValidHeaderValue(reason)) {
        throw std::invalid_argument("invalid HTTP response status line");
    }

    std::string response;
    response.reserve(96 + body.size());
    response.append("HTTP/1.1 ");
    response.append(std::to_string(status_code));
    response.push_back(' ');
    response.append(reason);
    response.append("\r\n");

    for (const auto& header : headers.entries()) {
        if (header.name == "content-length" || header.name == "connection") {
            continue;
        }
        if (!isValidHeaderName(header.name) || !isValidHeaderValue(header.value)) {
            throw std::invalid_argument("invalid HTTP response header");
        }
        response.append(header.name);
        response.append(": ");
        response.append(header.value);
        response.append("\r\n");
    }

    response.append("Content-Length: ");
    response.append(std::to_string(body.size()));
    response.append("\r\nConnection: ");
    response.append(close_connection ? "close" : "keep-alive");
    response.append("\r\n\r\n");
    if (!head_request) {
        response.append(body);
    }
    return response;
}

HttpResponse makeRequestError(ParseResult result) {
    HttpResponse response;
    response.close_connection = true;
    switch (result) {
        case ParseResult::BadRequest:
            response.status_code = 400;
            response.reason = "Bad Request";
            response.body = "bad request\n";
            break;
        case ParseResult::HeaderTooLarge:
            response.status_code = 431;
            response.reason = "Request Header Fields Too Large";
            response.body = "request header fields too large\n";
            break;
        case ParseResult::BodyTooLarge:
            response.status_code = 413;
            response.reason = "Content Too Large";
            response.body = "request body too large\n";
            break;
        case ParseResult::ExpectationFailed:
            response.status_code = 417;
            response.reason = "Expectation Failed";
            response.body = "unsupported expectation\n";
            break;
        case ParseResult::UnsupportedTransferEncoding:
            response.status_code = 501;
            response.reason = "Not Implemented";
            response.body = "transfer encoding is not supported\n";
            break;
        case ParseResult::HeadersReady:
        case ParseResult::BodyReady:
        case ParseResult::NeedMore:
        case ParseResult::Complete:
            throw std::logic_error("cannot convert a non-error parse result to a response");
    }
    return response;
}

}  // namespace pulsegate::http
