#include "pulsegate/http/router.h"

#include <gtest/gtest.h>

#include <boost/asio/bind_cancellation_slot.hpp>
#include <boost/asio/cancellation_signal.hpp>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/asio/use_future.hpp>
#include <chrono>
#include <stdexcept>

namespace {

using namespace std::chrono_literals;
using pulsegate::http::HttpMethod;
using pulsegate::http::HttpRequest;
using pulsegate::http::HttpResponse;
using pulsegate::http::RateLimitConfig;
using pulsegate::http::RequestContext;
using pulsegate::http::Route;
using pulsegate::http::Router;

HttpResponse invoke(Router& router, HttpRequest request) {
    boost::asio::io_context context;
    RequestContext request_context{.executor = context.get_executor(),
                                   .request_id = "test-request",
                                   .peer = {},
                                   .downstream = {},
                                   .set_current_proxy = {},
                                   .write_downstream = {}};
    auto future = boost::asio::co_spawn(context, router.handle(request_context, std::move(request)),
                                        boost::asio::use_future);
    context.run();
    return future.get();
}

using pulsegate::http::RateLimitDecision;
using pulsegate::http::SharedFailurePolicy;
using pulsegate::http::SharedRateLimitConfig;
using pulsegate::net::Awaitable;

HttpRequest sharedRequest() {
    HttpRequest request;
    request.method = HttpMethod::Get;
    request.target = "/catalog/42?token=secret";
    return request;
}

Route sharedRoute(int& handled) {
    return Route{.method = HttpMethod::Get,
                 .pattern = "/catalog/",
                 .name = "catalog",
                 .prefix_match = true,
                 .handler = [&handled](RequestContext&, HttpRequest) -> Awaitable<HttpResponse> {
                     ++handled;
                     co_return HttpResponse{};
                 },
                 .shared_rate_limit = {
                     .enabled = true, .requests_per_second = 10, .burst = 3, .timeout = 1000ms}};
}

TEST(RouterTest, SharedLimitRunsAfterLocalAdmissionBeforeProxyAndUsesRouteId) {
    int calls = 0, handled = 0;
    Router router;
    auto route = sharedRoute(handled);
    route.shared_rate_limit.failure_policy = SharedFailurePolicy::Local;
    route.shared_check = [&](std::string id,
                             SharedRateLimitConfig config) -> Awaitable<RateLimitDecision> {
        ++calls;
        EXPECT_EQ(id, "catalog");
        EXPECT_EQ(config.requests_per_second, 10);
        EXPECT_EQ(config.burst, 3);
        co_await boost::asio::post(boost::asio::use_awaitable);
        co_return RateLimitDecision{.allowed = false, .retry_after = 1001ms};
    };
    router.add(route, RateLimitConfig{.requests_per_second = 0.001, .burst = 1});
    const auto first = invoke(router, sharedRequest());
    EXPECT_EQ(first.status_code, 429);
    EXPECT_EQ(first.headers.get("Retry-After"), "2");
    EXPECT_EQ(first.headers.get("X-Request-Id"), "test-request");
    EXPECT_EQ(invoke(router, sharedRequest()).status_code, 429);
    EXPECT_EQ(calls, 1);
    EXPECT_EQ(handled, 0);
}

TEST(RouterTest, SharedLimitDisabledSkipsProviderAndEnabledRequiresOne) {
    int handled = 0;
    Router router;
    auto route = sharedRoute(handled);
    EXPECT_THROW(router.add(route), std::invalid_argument);
    route.shared_rate_limit.enabled = false;
    route.shared_check = [](std::string, SharedRateLimitConfig) -> Awaitable<RateLimitDecision> {
        ADD_FAILURE() << "disabled provider called";
        co_return RateLimitDecision{};
    };
    router.add(route);
    EXPECT_EQ(invoke(router, sharedRequest()).status_code, 200);
    EXPECT_EQ(handled, 1);
}

TEST(RouterTest, SharedLimitTimeoutCancelsWaitAndHonorsFailurePolicy) {
    for (bool local : {false, true}) {
        int handled = 0;
        bool cancelled = false;
        Router router;
        auto route = sharedRoute(handled);
        route.shared_rate_limit.timeout = 20ms;
        if (local) route.shared_rate_limit.failure_policy = SharedFailurePolicy::Local;
        route.shared_check = [&](std::string,
                                 SharedRateLimitConfig) -> Awaitable<RateLimitDecision> {
            boost::asio::steady_timer pending(co_await boost::asio::this_coro::executor, 2s);
            pulsegate::net::ErrorCode ec;
            co_await pending.async_wait(
                boost::asio::redirect_error(boost::asio::use_awaitable, ec));
            cancelled = ec == boost::asio::error::operation_aborted;
            co_return RateLimitDecision{};
        };
        if (local) {
            EXPECT_THROW(router.add(route), std::invalid_argument);
        }
        router.add(route, RateLimitConfig{.requests_per_second = 1, .burst = 1});
        const auto response = invoke(router, sharedRequest());
        EXPECT_TRUE(cancelled);
        EXPECT_EQ(response.status_code, local ? 200 : 503);
        EXPECT_EQ(handled, local ? 1 : 0);
        EXPECT_EQ(response.headers.get("X-Request-Id"), "test-request");
    }
}

TEST(RouterTest, SharedLimitCallerCancellationCannotFallBackToProxy) {
    boost::asio::io_context io;
    boost::asio::cancellation_signal cancel;
    RequestContext context{};
    context.executor = io.get_executor();
    int handled = 0;
    Router router;
    auto route = sharedRoute(handled);
    route.shared_rate_limit.failure_policy = SharedFailurePolicy::Local;
    route.shared_check = [&](std::string, SharedRateLimitConfig) -> Awaitable<RateLimitDecision> {
        boost::asio::steady_timer pending(io, 2s);
        boost::asio::post(io, [&] { cancel.emit(boost::asio::cancellation_type::terminal); });
        co_await pending.async_wait(boost::asio::use_awaitable);
        co_return RateLimitDecision{};
    };
    router.add(route, RateLimitConfig{.requests_per_second = 1, .burst = 1});
    auto result = boost::asio::co_spawn(
        io, router.handle(context, sharedRequest()),
        boost::asio::bind_cancellation_slot(cancel.slot(), boost::asio::use_future));
    io.run();
    try {
        (void)result.get();
        FAIL() << "caller cancellation was lost";
    } catch (const boost::system::system_error& error) {
        EXPECT_EQ(error.code(), boost::asio::error::operation_aborted);
    }
    EXPECT_EQ(handled, 0);
}

TEST(RouterTest, SharedLimitAllowsOnceAndFailsClosedOnProviderError) {
    int handled = 0, calls = 0;
    Router router;
    auto route = sharedRoute(handled);
    route.shared_check = [&](std::string, SharedRateLimitConfig) -> Awaitable<RateLimitDecision> {
        if (++calls > 1) throw std::runtime_error("private provider details");
        co_return RateLimitDecision{};
    };
    router.add(route);
    EXPECT_EQ(invoke(router, sharedRequest()).status_code, 200);
    const auto failed = invoke(router, sharedRequest());
    EXPECT_EQ(failed.status_code, 503);
    EXPECT_EQ(failed.body.find("private"), std::string::npos);
    EXPECT_EQ(handled, 1);
    EXPECT_EQ(calls, 2);
}

TEST(RouterTest, MatchesExactAndPrefixRoutesWithoutNetwork) {
    Router router;
    router.add(Route{
        .method = HttpMethod::Get,
        .pattern = "/items",
        .name = "items",
        .handler = [](RequestContext&, HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
            HttpResponse response;
            response.body = "items\n";
            co_return response;
        }});
    router.add(Route{
        .method = HttpMethod::Get,
        .pattern = "/static/",
        .name = "static",
        .prefix_match = true,
        .handler = [](RequestContext&, HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
            HttpResponse response;
            response.body = "static\n";
            co_return response;
        }});

    EXPECT_TRUE(router.match(HttpMethod::Get, "/items?offset=1"));
    EXPECT_TRUE(router.match(HttpMethod::Get, "/static/site.css"));
    EXPECT_FALSE(router.match(HttpMethod::Get, "/items/42"));
}

TEST(RouterTest, MapsNotFoundAndMethodNotAllowedWithRequestId) {
    Router router;
    router.add(Route{.method = HttpMethod::Get,
                     .pattern = "/only-get",
                     .name = "only_get",
                     .handler = [](RequestContext&, HttpRequest)
                         -> pulsegate::net::Awaitable<HttpResponse> { co_return HttpResponse{}; }});

    auto missing = invoke(router, HttpRequest{.method = HttpMethod::Get,
                                              .target = "/missing",
                                              .version_major = 1,
                                              .version_minor = 1,
                                              .headers = {},
                                              .body = {}});
    EXPECT_EQ(missing.status_code, 404);
    EXPECT_EQ(missing.headers.get("x-request-id"), "test-request");

    auto wrong_method = invoke(router, HttpRequest{.method = HttpMethod::Post,
                                                   .target = "/only-get",
                                                   .version_major = 1,
                                                   .version_minor = 1,
                                                   .headers = {},
                                                   .body = {}});
    EXPECT_EQ(wrong_method.status_code, 405);
    EXPECT_EQ(wrong_method.headers.get("allow"), "GET");
    EXPECT_EQ(wrong_method.headers.get("x-request-id"), "test-request");
}

TEST(RouterTest, AwaitsHandlerAndMapsExceptionToInternalServerError) {
    Router router;
    router.add(Route{.method = HttpMethod::Get,
                     .pattern = "/later",
                     .name = "later",
                     .handler = [](RequestContext& context,
                                   HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
                         boost::asio::steady_timer timer(context.executor);
                         timer.expires_after(1ms);
                         co_await timer.async_wait(pulsegate::net::use_awaitable);
                         HttpResponse response;
                         response.body = "later\n";
                         co_return response;
                     }});
    router.add(Route{
        .method = HttpMethod::Get,
        .pattern = "/throws",
        .name = "throws",
        .handler = [](RequestContext&, HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
            throw std::runtime_error("handler failure");
            co_return HttpResponse{};
        }});

    EXPECT_EQ(invoke(router, HttpRequest{.method = HttpMethod::Get,
                                         .target = "/later",
                                         .version_major = 1,
                                         .version_minor = 1,
                                         .headers = {},
                                         .body = {}})
                  .body,
              "later\n");
    auto failed = invoke(router, HttpRequest{.method = HttpMethod::Get,
                                             .target = "/throws",
                                             .version_major = 1,
                                             .version_minor = 1,
                                             .headers = {},
                                             .body = {}});
    EXPECT_EQ(failed.status_code, 500);
    EXPECT_EQ(failed.headers.get("x-request-id"), "test-request");
}

TEST(RouterTest, RejectsBeforeInvokingARouteHandlerWhenRouteLimitIsExhausted) {
    Router router;
    int calls = 0;
    router.add(Route{.method = HttpMethod::Get,
                     .pattern = "/limited",
                     .name = "limited",
                     .handler = [&calls](RequestContext&,
                                         HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
                         ++calls;
                         co_return HttpResponse{};
                     }},
               RateLimitConfig{.requests_per_second = 1.0,
                               .burst = 1.0,
                               .per_client = true,
                               .shard_count = 2,
                               .max_keys = 8,
                               .idle_ttl = std::chrono::seconds(1)});

    const HttpRequest request{.method = HttpMethod::Get,
                              .target = "/limited",
                              .version_major = 1,
                              .version_minor = 1,
                              .headers = {},
                              .body = {}};
    EXPECT_EQ(invoke(router, request).status_code, 200);
    const auto rejected = invoke(router, request);
    EXPECT_EQ(rejected.status_code, 429);
    EXPECT_EQ(rejected.headers.get("retry-after"), "1");
    EXPECT_EQ(rejected.headers.get("x-request-id"), "test-request");
    EXPECT_EQ(calls, 1);
}

TEST(RouterTest, PreservesExceptionMappingForAnAllowedRateLimitedRoute) {
    Router router;
    router.add(Route{.method = HttpMethod::Get,
                     .pattern = "/limited-throws",
                     .name = "limited-throws",
                     .handler = [](RequestContext&,
                                   HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
                         throw std::runtime_error("handler failure");
                         co_return HttpResponse{};
                     }},
               RateLimitConfig{.requests_per_second = 1.0, .burst = 1.0, .per_client = false});

    const auto response = invoke(router, HttpRequest{.method = HttpMethod::Get,
                                                     .target = "/limited-throws",
                                                     .version_major = 1,
                                                     .version_minor = 1,
                                                     .headers = {},
                                                     .body = {}});
    EXPECT_EQ(response.status_code, 500);
    EXPECT_EQ(response.headers.get("x-request-id"), "test-request");
}

TEST(RouterTest, AppliesAGlobalLimitBeforeRouteLookup) {
    Router router(RateLimitConfig{.requests_per_second = 1.0, .burst = 1.0, .per_client = false});
    router.setObservability(std::make_shared<pulsegate::http::Observability>());
    const HttpRequest request{.method = HttpMethod::Get,
                              .target = "/not-configured",
                              .version_major = 1,
                              .version_minor = 1,
                              .headers = {},
                              .body = {}};

    EXPECT_EQ(invoke(router, request).status_code, 404);
    const auto rejected = invoke(router, request);
    EXPECT_EQ(rejected.status_code, 429);
    EXPECT_EQ(rejected.headers.get("retry-after"), "1");
    EXPECT_NE(router.observability()->renderPrometheus().find(
                  "pulsegate_rate_limit_requests_total{outcome=\"rejected\",scope=\"global\"} 1\n"),
              std::string::npos);
}

TEST(RouterTest, RepeatedGetAndHeadEachInvokeTheHandler) {
    Router router;
    int calls = 0;
    const auto handler = [&calls](RequestContext&,
                                  HttpRequest) -> pulsegate::net::Awaitable<HttpResponse> {
        ++calls;
        HttpResponse response;
        response.body = "value\n";
        co_return response;
    };
    for (const auto method : {HttpMethod::Get, HttpMethod::Head}) {
        router.add(Route{.method = method, .pattern = "/item", .name = "item", .handler = handler});
    }

    const HttpRequest get{.method = HttpMethod::Get,
                          .target = "/item",
                          .version_major = 1,
                          .version_minor = 1,
                          .headers = {},
                          .body = {}};
    const auto first = invoke(router, get);
    const auto second = invoke(router, get);
    EXPECT_FALSE(first.headers.contains("x-cache"));
    EXPECT_FALSE(second.headers.contains("x-cache"));
    EXPECT_EQ(calls, 2);

    auto request = get;
    request.method = HttpMethod::Head;
    const auto head = invoke(router, std::move(request));
    EXPECT_FALSE(head.headers.contains("x-cache"));
    EXPECT_TRUE(head.serialize(true).ends_with("\r\n\r\n"));
    EXPECT_EQ(calls, 3);
}

}  // namespace
