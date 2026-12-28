#include "pulsegate/http/reverse_proxy.h"

#include <gtest/gtest.h>

#include <boost/asio/co_spawn.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/use_future.hpp>
#include <future>

namespace pulsegate::http {
namespace {

RequestContext context() {
    boost::asio::io_context io;
    return {.executor = io.get_executor(),
            .request_id = "request-42",
            .peer = {boost::asio::ip::make_address("192.0.2.9"), 4567},
            .downstream = {},
            .set_current_proxy = {},
            .write_downstream = {}};
}

TEST(ReverseProxyTest, RewritesRequestAndStripsHopByHopHeaders) {
    HttpRequest request;
    request.method = HttpMethod::Post;
    request.target = "/proxy/api/items";
    request.headers.add("Host", "untrusted.example");
    request.headers.add("Connection", "keep-alive, X-Remove");
    request.headers.add("Keep-Alive", "timeout=5");
    request.headers.add("X-Remove", "no");
    request.headers.add("X-Forwarded-For", "spoofed");
    request.headers.add("Content-Type", "application/json");
    request.headers.add("Content-Length", "999");
    request.body = "{}";

    const auto bytes = serializeUpstreamRequest(
        request, UpstreamEndpoint{.host = "backend.local", .service = "8081"}, context());
    EXPECT_TRUE(bytes.starts_with("POST /proxy/api/items HTTP/1.1\r\n"));
    EXPECT_NE(bytes.find("Host: backend.local:8081\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("content-type: application/json\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("X-Forwarded-For: 192.0.2.9\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("X-Request-Id: request-42\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("Content-Length: 2\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("Connection: keep-alive\r\n"), std::string::npos);
    EXPECT_EQ(bytes.find("keep-alive:"), std::string::npos);
    EXPECT_EQ(bytes.find("x-remove:"), std::string::npos);
    EXPECT_EQ(bytes.find("spoofed"), std::string::npos);
}

TEST(ReverseProxyTest, CanonicalizesOnlyUnambiguousHttpAuthorities) {
    for (const auto& [input, expected] : std::vector<std::pair<std::string_view, std::string_view>>{
             {"EXAMPLE.test:80", "example.test"},
             {"Gw.Local:3000", "gw.local:3000"},
             {"xn--example.test", "xn--example.test"},
             {"127.0.0.1:8080", "127.0.0.1:8080"},
             {"[2001:0DB8:0:0:0:0:0:1]:80", "[2001:db8::1]"},
             {"[::1]:65535", "[::1]:65535"},
             {"localhost", "localhost"}}) {
        const auto result = canonicalPublicAuthority(input);
        ASSERT_TRUE(result) << input;
        EXPECT_EQ(*result, expected);
    }
    for (const auto input : {"",
                             "http://example.test",
                             "u@example.test",
                             "example.test/path",
                             "example.test?",
                             "one,two",
                             "one two",
                             "one\t",
                             "example.test.",
                             "-host",
                             "host-",
                             "a..b",
                             "host:0",
                             "host:080",
                             "host:+80",
                             "host:65536",
                             "host:",
                             "host:1:2",
                             "127.1",
                             "127.0.0.01",
                             "2130706433",
                             "0x7f000001",
                             "0x7f.0.0.1",
                             "example.01",
                             "::1",
                             "[::1",
                             "[::1]suffix",
                             "[fe80::1%lo]",
                             "[::1]:",
                             "[::1]\r\n"}) {
        EXPECT_FALSE(canonicalPublicAuthority(input)) << input;
    }
    EXPECT_FALSE(canonicalPublicAuthority(std::string_view("[::1\0]", 6)));
}

TEST(ReverseProxyTest, StripsUntrustedAuthorityHeadersInDefaultMode) {
    HttpRequest request;
    request.method = HttpMethod::Get;
    request.target = "/proxy/";
    request.headers.add("Host", "public.test:3000");
    request.headers.add("X-Forwarded-Host", "spoof");
    request.headers.add("Forwarded", "host=spoof;proto=https");
    request.headers.add("X-Forwarded-Port", "spoof");
    request.headers.add("X-Forwarded-Ssl", "spoof");
    request.headers.add("X-Forwarded-Scheme", "spoof");
    request.headers.add("X-Forwarded-Protocol", "spoof");
    request.headers.add("X-Forwarded-Proto", "spoof");
    for (const auto name : {"X_Forwarded_Host", "X-Forwarded_Host", "X_Forwarded_Proto",
                            "X_Forwarded_For", "X_Request_Id", "X_Forwarded_Port",
                            "X_Forwarded_Ssl", "X-Forwarded_Scheme", "X_Forwarded_Protocol"}) {
        request.headers.add(name, "spoof");
    }
    request.headers.add("X-Application-Context", "keep");
    request.headers.add("X_Private_Context", "keep-underscore");
    const auto bytes = serializeUpstreamRequest(
        request, UpstreamEndpoint{.host = "backend.local", .service = "3000"}, context());
    EXPECT_NE(bytes.find("Host: backend.local:3000\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("X-Forwarded-Proto: http\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("x-application-context: keep\r\n"), std::string::npos);
    EXPECT_NE(bytes.find("x_private_context: keep-underscore\r\n"), std::string::npos);
    EXPECT_EQ(bytes.find("spoof"), std::string::npos);
    EXPECT_EQ(bytes.find("X-Forwarded-Host:"), std::string::npos);
    EXPECT_EQ(bytes.find("x-forwarded-host:"), std::string::npos);
}

TEST(ReverseProxyTest, ConfiguredAuthorityKeepsEndpointHostAndRebuildsOneTrustedHost) {
    HttpRequest request;
    request.method = HttpMethod::Post;
    request.target = "/proxy/login";
    request.headers.add("Host", "PUBLIC.Test:3000");
    request.headers.add("Connection", "close, X-Forwarded-Host, X-Remove");
    request.headers.add("X-Forwarded-Host", "spoof");
    request.headers.add("x-forwarded-host", "spoof2");
    request.headers.add("X_Forwarded_Host", "spoof3");
    request.headers.add("X-Forwarded_Host", "spoof4");
    request.headers.add("X_Forwarded_Proto", "spoof");
    request.headers.add("X_Forwarded_For", "spoof");
    request.headers.add("X_Request_Id", "spoof");
    request.headers.add("Forwarded", "host=spoof;proto=https");
    request.headers.add("X-Forwarded-Proto", "https");
    request.headers.add("X-Remove", "spoof");
    const UpstreamEndpoint upstream{.host = "backend.local", .service = "3000"};
    const auto bytes = serializeUpstreamRequest(request, upstream, context(), "public.test:3000");
    EXPECT_NE(bytes.find("Host: backend.local:3000\r\n"), std::string::npos);
    const auto host = bytes.find("X-Forwarded-Host: public.test:3000\r\n");
    ASSERT_NE(host, std::string::npos);
    EXPECT_EQ(bytes.find("X-Forwarded-Host:", host + 1), std::string::npos);
    EXPECT_EQ(bytes.find("x-forwarded-host:"), std::string::npos);
    EXPECT_NE(bytes.find("X-Forwarded-Proto: http\r\n"), std::string::npos);
    EXPECT_EQ(bytes.find("spoof"), std::string::npos);
    EXPECT_THROW((void)serializeUpstreamRequest(request, upstream, context(), "other.test"),
                 std::invalid_argument);
}

TEST(ReverseProxyTest, InvalidConfiguredAuthorityReturns400BeforeSelectingUpstream) {
    ProxyLimits limits;
    limits.public_authority = "PUBLIC.test:3000";
    boost::asio::io_context io;
    ReverseProxy proxy(io.get_executor(), {UpstreamEndpoint{.host = "127.0.0.1", .service = "0"}},
                       limits);
    RequestContext request_context{.executor = io.get_executor(),
                                   .request_id = "authority-test",
                                   .peer = {},
                                   .downstream = {},
                                   .set_current_proxy = {},
                                   .write_downstream = {}};
    for (const auto host :
         {"", "other.test:3000", "public.test", "public.test:bad", "public.test:3000,other.test",
          "duplicate", "absolute-form", "fragment", "backslash"}) {
        HttpRequest request;
        request.method = HttpMethod::Get;
        request.target = "/proxy/";
        if (std::string_view(host) == "duplicate") {
            request.headers.add("Host", "public.test:3000");
            request.headers.add("Host", "public.test:3000");
        } else if (std::string_view(host) == "absolute-form") {
            request.target = "http://public.test:3000/proxy/";
            request.headers.add("Host", "public.test:3000");
        } else if (std::string_view(host) == "fragment" || std::string_view(host) == "backslash") {
            request.target = std::string_view(host) == "fragment" ? "/proxy/#x" : "/proxy/\\x";
            request.headers.add("Host", "public.test:3000");
        } else if (*host) {
            request.headers.add("Host", host);
        }
        request.headers.add("X-Forwarded-Host", "public.test:3000");
        auto result = boost::asio::co_spawn(io, proxy(request_context, std::move(request)),
                                            boost::asio::use_future);
        io.run();
        EXPECT_EQ(result.get().status_code, 400);
        EXPECT_TRUE(request_context.upstream.empty());
        EXPECT_EQ(request_context.proxy_outcome, "invalid_authority");
        io.restart();
    }
}

TEST(ReverseProxyTest, MapsStructuredErrorsWithoutLeakingTransportDetails) {
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::DnsFailure).status_code, 502);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::ConnectTimeout).status_code, 504);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::ResponseTimeout).status_code, 504);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::Cancelled).status_code, 503);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::CircuitOpen).status_code, 503);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::Overloaded).status_code, 503);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::UnsupportedRequest).status_code, 501);
    EXPECT_EQ(makeProxyErrorResponse(ProxyError::InvalidAuthority).status_code, 400);
}

TEST(ReverseProxyTest, RequiresAtLeastOneWellFormedUpstream) {
    boost::asio::io_context io;
    EXPECT_THROW((ReverseProxy(io.get_executor(), {}, {})), std::invalid_argument);
    EXPECT_THROW((ReverseProxy(io.get_executor(), {UpstreamEndpoint{}}, {})),
                 std::invalid_argument);
}

TEST(ReverseProxyTest, BuildsHealthSnapshotUsingConfiguredThresholds) {
    boost::asio::io_context io;
    ProxyLimits limits;
    limits.health_thresholds = {.healthy_threshold = 1, .unhealthy_threshold = 1};
    ReverseProxy proxy(io.get_executor(),
                       {UpstreamEndpoint{.host = "backend.local", .service = "8081"}}, limits);
    const auto health = proxy.health();
    health->recordFailure("backend.local:8081");
    EXPECT_FALSE(health->isHealthy("backend.local:8081"));

    limits.health_thresholds.healthy_threshold = 0;
    EXPECT_THROW(
        (ReverseProxy(io.get_executor(),
                      {UpstreamEndpoint{.host = "backend.local", .service = "8081"}}, limits)),
        std::invalid_argument);

    limits.health_thresholds = {};
    limits.max_in_flight_requests = 0;
    EXPECT_THROW(
        (ReverseProxy(io.get_executor(),
                      {UpstreamEndpoint{.host = "backend.local", .service = "8081"}}, limits)),
        std::invalid_argument);
}

}  // namespace
}  // namespace pulsegate::http
