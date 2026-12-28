#include "pulsegate/http/http_response_parser.h"

#include <gtest/gtest.h>

namespace pulsegate::http {
namespace {

TEST(HttpResponseParserTest, ExposesValidatedFixedBodyLengthOnlyForBodyFraming) {
    net::Buffer input;
    HttpResponseParser parser;
    std::string body;
    const auto headers = [&](std::string_view status, std::string_view fields, bool head = false) {
        parser.reset(head);
        input.clear();
        EXPECT_FALSE(parser.fixedBodyLength());
        input.append(status);
        input.append(fields);
        input.append("\r\n");
        return parser.next(input, body);
    };
    constexpr auto ok = "HTTP/1.1 200 OK\r\n";
    for (const auto fields : {"Content-Length: 0002\r\n", "Content-Length:\t2 \r\n"}) {
        ASSERT_EQ(headers(ok, fields), ResponseParseResult::HeadersReady);
        EXPECT_EQ(parser.fixedBodyLength(), 2U);
        input.append("abextra");
        body.clear();
        ASSERT_EQ(parser.next(input, body), ResponseParseResult::BodyReady);
        EXPECT_EQ(body, "ab");
        EXPECT_EQ(parser.next(input, body), ResponseParseResult::Complete);
        EXPECT_EQ(input.readableView(), "extra");
    }
    ASSERT_EQ(headers(ok, "Content-Length: 0\r\n"), ResponseParseResult::HeadersReady);
    EXPECT_EQ(parser.fixedBodyLength(), 0U);
    for (const auto fields :
         {"Content-Length: 1\r\nContent-Length: 1\r\n",
          "Content-Length: 1\r\nContent-Length: 2\r\n",
          "Content-Length: 1\r\nTransfer-Encoding: chunked\r\n", "Content-Length: 1, 1\r\n",
          "Content-Length: +1\r\n", "Content-Length: 1x\r\n", "Content-Length: \r\n"}) {
        EXPECT_EQ(headers(ok, fields), ResponseParseResult::BadResponse);
        EXPECT_FALSE(parser.fixedBodyLength());
    }
    EXPECT_EQ(headers(ok, "Content-Length: 1048577\r\n"), ResponseParseResult::BodyTooLarge);
    EXPECT_FALSE(parser.fixedBodyLength());
    for (const auto fields : {"Transfer-Encoding: chunked\r\n", ""}) {
        ASSERT_EQ(headers(ok, fields), ResponseParseResult::HeadersReady);
        EXPECT_FALSE(parser.fixedBodyLength());
    }
    ASSERT_EQ(headers(ok, "Content-Length: 9\r\n", true), ResponseParseResult::HeadersReady);
    EXPECT_FALSE(parser.fixedBodyLength());
    for (const auto status : {"HTTP/1.1 204 No Content\r\n", "HTTP/1.1 304 Not Modified\r\n"}) {
        ASSERT_EQ(headers(status, "Content-Length: 9\r\n"), ResponseParseResult::HeadersReady);
        EXPECT_FALSE(parser.fixedBodyLength());
    }
}

TEST(HttpResponseParserTest, StreamsLargeBodiesThroughSmallWindowWithoutRetainingPayload) {
    for (const auto framing :
         {"Content-Length: 1048576\r\n", "Transfer-Encoding: chunked\r\n", ""}) {
        net::Buffer input(128, 1024);
        HttpResponseParser parser;
        std::string piece;
        input.append("HTTP/1.1 103 Early Hints\r\n\r\nHTTP/1.1 200 OK\r\n");
        input.append(framing);
        input.append("\r\n");
        ASSERT_EQ(parser.next(input, piece), ResponseParseResult::HeadersReady);
        EXPECT_EQ(parser.response().status_code, 200);
        if (parser.chunked()) input.append("100000;ext=1\r\n");
        ASSERT_EQ(parser.next(input, piece), ResponseParseResult::NeedMore);
        for (int i = 0; i < 1024; ++i) {
            const std::string expected(1024, static_cast<char>(i % 251));
            input.append(expected);
            ASSERT_EQ(parser.next(input, piece), ResponseParseResult::BodyReady);
            EXPECT_EQ(piece, expected);
            EXPECT_TRUE(parser.response().body.empty());
            EXPECT_EQ(input.readableBytes(), 0U);
            piece.clear();
        }
        if (parser.chunked()) {
            input.append("\r");
            EXPECT_EQ(parser.next(input, piece), ResponseParseResult::NeedMore);
            input.append("\n0\r\nX-End: yes\r\n\r\n");
        }
        if (std::string_view(framing).empty()) {
            EXPECT_EQ(parser.next(input, piece), ResponseParseResult::NeedMore);
            EXPECT_EQ(parser.finishOnEof(), ResponseParseResult::Complete);
            EXPECT_FALSE(parser.reusable());
        } else {
            input.append("NEXT");
            EXPECT_EQ(parser.next(input, piece), ResponseParseResult::Complete);
            EXPECT_EQ(input.readableView(), "NEXT");
        }
    }
}

TEST(HttpResponseParserTest, DrainingFragmentsDoesNotResetLimitOrSkipChunkEnd) {
    HttpResponseParser parser({.max_body_bytes = 3});
    net::Buffer input;
    std::string piece;
    input.append("HTTP/1.1 200 OK\r\n\r\nabc");
    ASSERT_EQ(parser.next(input, piece), ResponseParseResult::HeadersReady);
    ASSERT_EQ(parser.next(input, piece), ResponseParseResult::BodyReady);
    piece.clear();
    input.append("d");
    EXPECT_EQ(parser.next(input, piece), ResponseParseResult::BodyTooLarge);
    parser.reset();
    input.clear();
    input.append("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabcXX");
    ASSERT_EQ(parser.next(input, piece), ResponseParseResult::HeadersReady);
    ASSERT_EQ(parser.next(input, piece), ResponseParseResult::BodyReady);
    EXPECT_EQ(parser.next(input, piece), ResponseParseResult::BadResponse);
    EXPECT_FALSE(parser.reusable());
}

TEST(HttpResponseParserTest, ConsumesPartialChunkBeforeItsTerminatorArrives) {
    net::Buffer input;
    HttpResponseParser parser;
    input.append("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n10000\r\nabc");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::NeedMore);
    EXPECT_EQ(input.readableBytes(), 0U);
    EXPECT_EQ(parser.finishOnEof(), ResponseParseResult::PrematureEof);
}

TEST(HttpResponseParserTest, ChecksCumulativeLimitAtChunkDeclaration) {
    net::Buffer input;
    HttpResponseParser parser({.max_body_bytes = 5});
    input.append("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n3\r\n");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::BodyTooLarge);
}

TEST(HttpResponseParserTest, CompleteFixedLengthResponseWithCloseIsNotReusable) {
    net::Buffer input;
    HttpResponseParser parser;
    input.append("HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok");
    ASSERT_EQ(parser.parse(input), ResponseParseResult::Complete);
    EXPECT_FALSE(parser.reusable());
}

TEST(HttpResponseParserTest, ParsesFragmentedContentLengthResponse) {
    net::Buffer input;
    HttpResponseParser parser;
    input.append("HTTP/1.1 200 OK\r\nContent-Length: 5\r\nX-Test: yes\r\n\r\nhe");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::NeedMore);
    input.append("lloNEXT");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::Complete);
    const auto response = parser.takeResponse();
    EXPECT_EQ(response.status_code, 200);
    EXPECT_EQ(response.body, "hello");
    EXPECT_EQ(input.readableView(), "NEXT");
    EXPECT_TRUE(parser.reusable());
}

TEST(HttpResponseParserTest, DecodesChunkedResponseAndRejectsConflictingLength) {
    net::Buffer input;
    HttpResponseParser parser;
    input.append(
        "HTTP/1.1 200 OK\r\nTransfer-Encoding: "
        "chunked\r\n\r\n4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::Complete);
    EXPECT_EQ(parser.takeResponse().body, "Wikipedia");

    parser.reset();
    input.clear();
    input.append("HTTP/1.1 200 OK\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::BadResponse);
}

TEST(HttpResponseParserTest, HandlesHeadAndEofDelimitedBodies) {
    net::Buffer input;
    HttpResponseParser head_parser({}, true);
    input.append("HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\n");
    EXPECT_EQ(head_parser.parse(input), ResponseParseResult::Complete);
    EXPECT_TRUE(head_parser.takeResponse().body.empty());

    HttpResponseParser eof_parser;
    input.clear();
    input.append("HTTP/1.0 200 OK\r\n\r\nabc");
    EXPECT_EQ(eof_parser.parse(input), ResponseParseResult::NeedMore);
    EXPECT_EQ(eof_parser.finishOnEof(), ResponseParseResult::Complete);
    auto response = eof_parser.takeResponse();
    EXPECT_EQ(response.body, "abc");
    EXPECT_TRUE(response.close_connection);
}

TEST(HttpResponseParserTest, SkipsInformationalResponseBeforeFinalResponse) {
    net::Buffer input;
    HttpResponseParser parser;
    input.append(
        "HTTP/1.1 100 Continue\r\nX-Trace: upstream\r\n\r\n"
        "HTTP/1.1 201 Created\r\nContent-Length: 2\r\n\r\nok");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::Complete);
    const auto response = parser.takeResponse();
    EXPECT_EQ(response.status_code, 201);
    EXPECT_EQ(response.body, "ok");
}

TEST(HttpResponseParserTest, RejectsPrematureEofAndBodyLimit) {
    net::Buffer input;
    HttpResponseParser parser({.max_body_bytes = 3});
    input.append("HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::BodyTooLarge);
    parser.reset();
    input.clear();
    input.append("HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\na");
    EXPECT_EQ(parser.parse(input), ResponseParseResult::NeedMore);
    EXPECT_EQ(parser.finishOnEof(), ResponseParseResult::PrematureEof);
}

TEST(HttpResponseParserTest, ReuseRequiresPersistentVersionAndCompleteFraming) {
    const auto check = [](std::string_view wire, bool reusable, bool head = false) {
        SCOPED_TRACE(wire);
        net::Buffer input;
        HttpResponseParser parser({}, head);
        input.append(wire);
        ASSERT_EQ(parser.parse(input), ResponseParseResult::Complete);
        EXPECT_EQ(parser.reusable(), reusable);
    };
    check("HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n", false);
    check("HTTP/1.0 200 OK\r\nConnection: Keep-Alive\r\nContent-Length: 0\r\n\r\n", true);
    check(
        "HTTP/1.1 200 OK\r\nConnection: upgrade, ClOsE\r\ncOnNection: keep-alive\r\n"
        "Content-Length: 0\r\n\r\n",
        false);
    check(
        "HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nConnection: close\r\n"
        "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        false);
    check("HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 7\r\n\r\n", false, true);
    check("HTTP/1.1 200 OK\r\nConnection: x-close\r\nContent-Length: 7\r\n\r\n", true, true);

    net::Buffer input;
    HttpResponseParser parser;
    input.append("HTTP/1.1 200 OK\r\nConnection: keep-alive\r\n\r\nabc");
    ASSERT_EQ(parser.parse(input), ResponseParseResult::NeedMore);
    EXPECT_FALSE(parser.reusable());
    ASSERT_EQ(parser.finishOnEof(), ResponseParseResult::Complete);
    EXPECT_FALSE(parser.reusable());
}

}  // namespace
}  // namespace pulsegate::http
