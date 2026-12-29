#include "pulsegate/http/http_parser.h"

#include <gtest/gtest.h>

#include <string>
#include <string_view>

#include "pulsegate/http/http_response.h"

namespace {

using pulsegate::http::HttpMethod;
using pulsegate::http::HttpParser;
using pulsegate::http::HttpParserLimits;
using pulsegate::http::HttpResponse;
using pulsegate::http::ParseResult;
using pulsegate::net::Buffer;

constexpr std::string_view kValidGet = "GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n";

TEST(HttpParserTest, ParsesCompleteGetInOneInput) {
    Buffer input;
    HttpParser parser;
    input.append(kValidGet);

    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    const auto& request = parser.request();
    EXPECT_EQ(request.method, HttpMethod::Get);
    EXPECT_EQ(request.target, "/health");
    ASSERT_TRUE(request.headers.get("host").has_value());
    EXPECT_EQ(*request.headers.get("host"), "localhost");
    EXPECT_TRUE(request.keepAlive());
}

TEST(HttpParserTest, CompletesWhenFedOneByteAtATime) {
    Buffer input;
    HttpParser parser;
    ParseResult result = ParseResult::NeedMore;

    for (const char byte : kValidGet) {
        input.append(std::string_view(&byte, 1));
        result = parser.parse(input);
    }

    EXPECT_EQ(result, ParseResult::Complete);
    EXPECT_EQ(parser.request().target, "/health");
}

TEST(HttpParserTest, HandlesCrlfAcrossBufferWrites) {
    Buffer input(8, 128);
    HttpParser parser;
    input.append("GET / HTTP/1.1\r");
    EXPECT_EQ(parser.parse(input), ParseResult::NeedMore);
    input.append("\nHost: local\r");
    EXPECT_EQ(parser.parse(input), ParseResult::NeedMore);
    input.append("\n\r");
    EXPECT_EQ(parser.parse(input), ParseResult::NeedMore);
    input.append("\n");

    EXPECT_EQ(parser.parse(input), ParseResult::Complete);
}

TEST(HttpParserTest, NormalizesHeaderNamesForLookup) {
    Buffer input;
    HttpParser parser;
    input.append("GET / HTTP/1.1\r\nHoSt: localhost\r\nX-MiXeD: Value\r\n\r\n");

    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    ASSERT_TRUE(parser.request().headers.get("x-mixed").has_value());
    EXPECT_EQ(*parser.request().headers.get("X-MIXED"), "Value");
}

TEST(HttpParserTest, RejectsHttp11RequestWithoutHost) {
    Buffer input;
    HttpParser parser;
    input.append("GET / HTTP/1.1\r\n\r\n");

    EXPECT_EQ(parser.parse(input), ParseResult::BadRequest);
}

TEST(HttpParserTest, RejectsDuplicateAndEmptyHttp11Host) {
    for (const auto text :
         {"GET / HTTP/1.1\r\nHost: one\r\nHoSt: one\r\n\r\n",
          "GET / HTTP/1.1\r\nHost: one\r\nHost: two\r\n\r\n", "GET / HTTP/1.1\r\nHost: \t\r\n\r\n",
          "GET / HTTP/1.0\r\nHost: one\r\nHost: one\r\n\r\n"}) {
        Buffer input;
        HttpParser parser;
        input.append(text);
        EXPECT_EQ(parser.parse(input), ParseResult::BadRequest);
    }
}

TEST(HttpParserTest, PreservesHttp10WithoutHostAndHttp11WithOneHost) {
    for (const auto text :
         {"GET / HTTP/1.0\r\n\r\n", "GET / HTTP/1.1\r\nHost: REAL.example:8080\r\n\r\n"}) {
        Buffer input;
        HttpParser parser;
        input.append(text);
        EXPECT_EQ(parser.parse(input), ParseResult::Complete);
    }
}

TEST(HttpParserTest, RejectsMalformedRequestLine) {
    Buffer input;
    HttpParser parser;
    input.append("GET /\r\nHost: localhost\r\n\r\n");

    EXPECT_EQ(parser.parse(input), ParseResult::BadRequest);
}

TEST(HttpParserTest, RejectsHeaderPastConfiguredLimit) {
    Buffer input;
    HttpParserLimits limits;
    limits.max_request_line_bytes = 32;
    limits.max_header_bytes = 48;
    limits.max_header_line_bytes = 32;
    HttpParser parser(limits);
    input.append("GET / HTTP/1.1\r\nHost: localhost\r\nX-Long: 12345678901234567890\r\n\r\n");

    EXPECT_EQ(parser.parse(input), ParseResult::HeaderTooLarge);
}

TEST(HttpParserTest, WaitsForTheEntireContentLengthBody) {
    Buffer input;
    HttpParser parser;
    input.append("POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\n\r\nabc");

    EXPECT_EQ(parser.parse(input), ParseResult::NeedMore);
    input.append("de");
    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    EXPECT_EQ(parser.request().body, "abcde");
}

TEST(HttpParserTest, RejectsBodyOverConfiguredLimit) {
    Buffer input;
    HttpParserLimits limits;
    limits.max_body_bytes = 4;
    HttpParser parser(limits);
    input.append("POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\n\r\nabcde");

    EXPECT_EQ(parser.parse(input), ParseResult::BodyTooLarge);
}

TEST(HttpParserTest, RejectsConflictingContentLength) {
    Buffer input;
    HttpParser parser;
    input.append(
        "POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1\r\n"
        "Content-Length: 2\r\n\r\na");

    EXPECT_EQ(parser.parse(input), ParseResult::BadRequest);
}

TEST(HttpParserTest, RejectsUnsupportedTransferEncoding) {
    Buffer input;
    HttpParser parser;
    input.append("POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: gzip, chunked\r\n\r\n");

    EXPECT_EQ(parser.parse(input), ParseResult::UnsupportedTransferEncoding);
}

constexpr std::string_view kChunkedHead =
    "POST /echo HTTP/1.1\r\nHost: local\r\nTransfer-Encoding: ChUnKeD\r\nTrailer: Note\r\n\r\n";

TEST(HttpParserTest, DecodesFragmentedChunksExtensionsAndDiscardsTrailers) {
    Buffer in(2, 128);
    HttpParser parser;
    std::string wire(kChunkedHead);
    wire += "3 ; flag ; ext = \"quoted\\\"value\"\r\n";
    wire.append("a\0b", 3);
    wire += "\r\n0002\r\ncd\r\n00\r\nNote: end\r\n\r\n";
    for (std::size_t i = 0; i < wire.size(); ++i) {
        in.append(std::string_view(wire).substr(i, 1));
        EXPECT_EQ(parser.parse(in),
                  i + 1 == wire.size() ? ParseResult::Complete : ParseResult::NeedMore);
    }
    const auto request = parser.takeRequest();
    EXPECT_EQ(request.body, std::string("a\0bcd", 5));
    EXPECT_EQ(request.headers.get("content-length"), "5");
    for (auto name : {"transfer-encoding", "trailer", "note"})
        EXPECT_FALSE(request.headers.contains(name));
}

TEST(HttpParserTest, ChunkTerminatorLeavesFollowingRequestUntouched) {
    Buffer in;
    HttpParser parser;
    in.append(kChunkedHead);
    in.append("0\r\n\r\n");
    in.append(kValidGet);
    ASSERT_EQ(parser.parse(in), ParseResult::Complete);
    EXPECT_TRUE(parser.request().body.empty());
    EXPECT_EQ(in.readableView(), kValidGet);
    parser.reset();
    EXPECT_EQ(parser.parse(in), ParseResult::Complete);
}

TEST(HttpParserTest, YieldsAtMostTheRequestedBodySliceForBothFramings) {
    for (bool chunks : {false, true}) {
        Buffer in;
        HttpParser parser;
        if (chunks) {
            in.append(kChunkedHead);
            in.append("5\r\nhello\r\n0\r\n\r\n");
        } else
            in.append("POST / HTTP/1.1\r\nHost: test\r\nContent-Length: 5\r\n\r\nhello");
        std::string output;
        ASSERT_EQ(parser.next(in, output, 2), ParseResult::HeadersReady);
        EXPECT_TRUE(output.empty());
        for (const auto expected : {"he", "ll", "o"}) {
            output.clear();
            ASSERT_EQ(parser.next(in, output, 2), ParseResult::BodyReady);
            EXPECT_EQ(output, expected);
        }
        EXPECT_EQ(parser.next(in, output, 2), ParseResult::Complete);
    }
}

TEST(HttpParserTest, RejectsAmbiguousOrUnsupportedBodyFraming) {
    for (auto head :
         {"Content-Length: 2\r\nTransfer-Encoding: chunked", "Transfer-Encoding: chunked, gzip",
          "Transfer-Encoding: chunked, chunked", "Transfer-Encoding: gzip",
          "Transfer-Encoding: chunked; level=1", "Transfer-Encoding: chunked,"}) {
        Buffer in;
        HttpParser parser;
        in.append("POST / HTTP/1.1\r\nHost: local\r\n");
        in.append(head);
        in.append("\r\n\r\n");
        EXPECT_EQ(parser.parse(in), ParseResult::BadRequest);
    }
    Buffer in;
    HttpParser parser;
    in.append("POST / HTTP/1.0\r\nTransfer-Encoding: chunked\r\n\r\n");
    EXPECT_EQ(parser.parse(in), ParseResult::BadRequest);
}

TEST(HttpParserTest, EnforcesSyntaxAndBoundsBeforeNextBodyRead) {
    HttpParserLimits limits;
    limits.max_body_bytes = 5;
    for (const auto& [suffix, expected] :
         std::initializer_list<std::pair<std::string_view, ParseResult>>{
             {"6\r\n", ParseResult::BodyTooLarge},
             {"4\r\nabcd\r\n2\r\n", ParseResult::BodyTooLarge},
             {"ffffffffffffffffffff\r\n", ParseResult::BodyTooLarge},
             {"1;foo=\"bad\r\n", ParseResult::BadRequest},
             {"1;=x\r\n", ParseResult::BadRequest},
             {"1\r\naxx", ParseResult::BadRequest},
             {"0\r\nnot-a-field\r\n", ParseResult::BadRequest},
             {"0\r\nContent-Length: 0\r\n", ParseResult::BadRequest}}) {
        Buffer in;
        HttpParser parser(limits);
        in.append(kChunkedHead);
        in.append(suffix);
        EXPECT_EQ(parser.parse(in), expected);
        EXPECT_EQ(parser.parse(in), expected);
    }
    limits.max_header_line_bytes = 32;
    Buffer in;
    HttpParser parser(limits);
    in.append(kChunkedHead);
    in.append("1;" + std::string(35, 'x'));
    EXPECT_EQ(parser.parse(in), ParseResult::HeaderTooLarge);
}

TEST(HttpParserTest, BoundsMetadataAcrossFragmentsAndTrailers) {
    HttpParserLimits limits;
    limits.max_header_bytes = 96;
    limits.max_header_count = 3;
    auto parse = [&](std::string_view suffix) {
        Buffer in;
        HttpParser p(limits);
        in.append(kChunkedHead);
        in.append(suffix);
        return p.parse(in);
    };
    EXPECT_EQ(parse("0\r\nOne: 1\r\n\r\n"), ParseResult::HeaderTooLarge);
    std::string line = "1;" + std::string(58, 'a') + "\r\nx\r\n";
    EXPECT_EQ(parse(line + line), ParseResult::HeaderTooLarge);
}

TEST(HttpParserTest, PreservesPipelinedBytesForTheNextRequest) {
    Buffer input;
    HttpParser parser;
    input.append(
        "GET /one HTTP/1.1\r\nHost: localhost\r\n\r\n"
        "GET /two HTTP/1.1\r\nHost: localhost\r\n\r\n");

    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    EXPECT_EQ(parser.takeRequest().target, "/one");
    parser.reset();
    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    EXPECT_EQ(parser.takeRequest().target, "/two");
    EXPECT_EQ(input.readableBytes(), 0U);
}

TEST(HttpParserTest, RejectsBareNewlineInHeaderValue) {
    Buffer input;
    HttpParser parser;
    input.append("GET / HTTP/1.1\r\nHost: localhost\r\nX-Test: good\nbad\r\n\r\n");

    EXPECT_EQ(parser.parse(input), ParseResult::BadRequest);
}

TEST(HttpParserTest, AppliesHttp10AndHttp11KeepAliveRules) {
    Buffer input;
    HttpParser parser;
    input.append("GET / HTTP/1.0\r\n\r\n");
    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    EXPECT_FALSE(parser.request().keepAlive());

    parser.takeRequest();
    parser.reset();
    input.append("GET / HTTP/1.0\r\nConnection: keep-alive\r\n\r\n");
    ASSERT_EQ(parser.parse(input), ParseResult::Complete);
    EXPECT_TRUE(parser.request().keepAlive());
}

TEST(HttpResponseTest, SerializesOwnedResponseAndSuppressesHeadBody) {
    HttpResponse response;
    response.headers.add("X-Request-Id", "abc");
    response.body = "hello";

    const auto get_bytes = response.serialize(false);
    EXPECT_NE(get_bytes.find("Content-Length: 5\r\n"), std::string::npos);
    EXPECT_NE(get_bytes.find("x-request-id: abc\r\n"), std::string::npos);
    EXPECT_TRUE(get_bytes.ends_with("\r\n\r\nhello"));

    const auto head_bytes = response.serialize(true);
    EXPECT_NE(head_bytes.find("Content-Length: 5\r\n"), std::string::npos);
    EXPECT_TRUE(head_bytes.ends_with("\r\n\r\n"));
}

TEST(HttpResponseTest, RejectsHeaderInjection) {
    HttpResponse response;
    response.headers.add("X-Test", "safe\r\nInjected: yes");

    EXPECT_THROW(static_cast<void>(response.serialize(false)), std::invalid_argument);
}

}  // namespace
