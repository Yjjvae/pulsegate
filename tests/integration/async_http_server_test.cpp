#include <gtest/gtest.h>
#include <netinet/tcp.h>

#include <array>
#include <atomic>
#include <boost/asio/buffer.hpp>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/detached.hpp>
#include <boost/asio/executor_work_guard.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/ip/tcp.hpp>
#include <boost/asio/read.hpp>
#include <boost/asio/read_until.hpp>
#include <boost/asio/socket_base.hpp>
#include <boost/asio/use_future.hpp>
#include <boost/asio/write.hpp>
#include <boost/system/system_error.hpp>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <future>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include "pulsegate/http/http_server.h"
#include "pulsegate/http/reverse_proxy.h"
#include "pulsegate/runtime/asio_runtime.h"

namespace {

namespace asio = boost::asio;
using tcp = asio::ip::tcp;
using pulsegate::http::HttpServer;
using pulsegate::http::SessionLimits;
using pulsegate::http::StopReason;
using pulsegate::net::ListenConfig;

constexpr std::string_view kHealthRequest =
    "GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n";

class RunningServer {
   public:
    explicit RunningServer(SessionLimits limits = {})
        : server_(context_, ListenConfig{.host = "127.0.0.1", .port = 0}, {}, limits) {
        server_.start();
        thread_ = std::jthread([this] { context_.run(); });
    }

    RunningServer(const RunningServer&) = delete;
    RunningServer& operator=(const RunningServer&) = delete;

    ~RunningServer() {
        server_.stop();
        if (thread_.joinable()) {
            thread_.join();
        }
    }

    [[nodiscard]] tcp::endpoint endpoint() const {
        return server_.localEndpoint();
    }
    void stop() {
        server_.stop();
    }
    void stopAndJoin() {
        server_.stop();
        if (thread_.joinable()) {
            thread_.join();
        }
    }
    template <typename Handler>
    void beginDrain(std::chrono::milliseconds grace, Handler&& handler) {
        asio::post(context_, [this, grace, handler = std::forward<Handler>(handler)]() mutable {
            server_.beginDrain(grace, std::move(handler));
        });
    }
    [[nodiscard]] bool isDraining() const {
        return server_.isDraining();
    }
    [[nodiscard]] std::size_t connectionCount() const {
        return server_.connectionCount();
    }
    [[nodiscard]] std::size_t closedCount(StopReason reason) const {
        return server_.closedCount(reason);
    }

   private:
    asio::io_context context_{1};
    HttpServer server_;
    std::jthread thread_;
};

class MultiThreadedRunningServer {
   public:
    MultiThreadedRunningServer(std::size_t thread_count,
                               pulsegate::http::RequestHandler handler = {},
                               SessionLimits limits = {})
        : runtime_(thread_count),
          server_(runtime_.context(), ListenConfig{.host = "127.0.0.1", .port = 0},
                  std::move(handler), limits) {
        server_.start();
        runtime_.start();
    }

    MultiThreadedRunningServer(const MultiThreadedRunningServer&) = delete;
    MultiThreadedRunningServer& operator=(const MultiThreadedRunningServer&) = delete;

    ~MultiThreadedRunningServer() {
        stopAndJoin();
    }

    [[nodiscard]] tcp::endpoint endpoint() const {
        return server_.localEndpoint();
    }
    void stop() {
        server_.stop();
    }
    void stopAndJoin() {
        server_.stop();
        runtime_.requestStop();
        runtime_.join();
    }
    [[nodiscard]] std::size_t connectionCount() const {
        return server_.connectionCount();
    }
    [[nodiscard]] std::size_t closedCount(StopReason reason) const {
        return server_.closedCount(reason);
    }

   private:
    pulsegate::runtime::AsioRuntime runtime_;
    HttpServer server_;
};

class MockUpstream {
   public:
    explicit MockUpstream(std::vector<std::string> response_fragments,
                          std::size_t requests_to_serve = 1,
                          std::chrono::milliseconds response_delay = std::chrono::milliseconds(0),
                          bool send_eof = false)
        : acceptor_(context_, tcp::endpoint(asio::ip::make_address("127.0.0.1"), 0)),
          response_fragments_(std::move(response_fragments)),
          requests_to_serve_(requests_to_serve),
          response_delay_(response_delay) {
        socket_ = std::make_shared<tcp::socket>(context_);
        thread_ = std::jthread([this, send_eof] {
            try {
                acceptor_.accept(*socket_);
                connection_count_.fetch_add(1, std::memory_order_relaxed);
                std::array<char, 1024> storage{};
                for (std::size_t request_index = 0; request_index < requests_to_serve_;
                     ++request_index) {
                    std::string current_request;
                    std::size_t expected_body_bytes = 0;
                    bool headers_complete = false;
                    for (;;) {
                        const auto count = socket_->read_some(asio::buffer(storage));
                        current_request.append(storage.data(), count);
                        const auto header_end = current_request.find("\r\n\r\n");
                        if (header_end != std::string::npos && !headers_complete) {
                            const auto content_length = current_request.find("Content-Length: ");
                            if (content_length != std::string::npos &&
                                content_length < header_end) {
                                const auto begin =
                                    content_length + std::string_view("Content-Length: ").size();
                                const auto end = current_request.find("\r\n", begin);
                                const auto [parsed_end, error] = std::from_chars(
                                    current_request.data() + begin, current_request.data() + end,
                                    expected_body_bytes);
                                if (error != std::errc{} ||
                                    parsed_end != current_request.data() + end) {
                                    throw std::runtime_error(
                                        "mock upstream received an invalid Content-Length");
                                }
                            }
                            headers_complete = true;
                        }
                        if (headers_complete &&
                            current_request.size() >= header_end + 4 + expected_body_bytes) {
                            break;
                        }
                    }
                    request_.append(current_request);
                    request_started_.store(true, std::memory_order_release);
                    if (response_delay_ > std::chrono::milliseconds::zero()) {
                        std::this_thread::sleep_for(response_delay_);
                    }
                    for (const auto& fragment : response_fragments_) {
                        asio::write(*socket_, asio::buffer(fragment));
                    }
                }
                if (send_eof) {
                    socket_->shutdown(tcp::socket::shutdown_send);
                }
                received_.store(true, std::memory_order_release);
            } catch (const boost::system::system_error&) {
            }
        });
    }

    MockUpstream(const MockUpstream&) = delete;
    MockUpstream& operator=(const MockUpstream&) = delete;

    ~MockUpstream() {
        boost::system::error_code ignored;
        acceptor_.close(ignored);
        socket_->close(ignored);
        if (thread_.joinable()) thread_.join();
    }

    [[nodiscard]] tcp::endpoint endpoint() const {
        return acceptor_.local_endpoint();
    }
    [[nodiscard]] const std::string& request() const {
        return request_;
    }
    [[nodiscard]] bool received() const {
        return received_.load(std::memory_order_acquire);
    }
    [[nodiscard]] bool requestStarted() const {
        return request_started_.load(std::memory_order_acquire);
    }
    [[nodiscard]] std::size_t connectionCount() const {
        return connection_count_.load(std::memory_order_relaxed);
    }

   private:
    asio::io_context context_{1};
    tcp::acceptor acceptor_;
    std::vector<std::string> response_fragments_;
    std::size_t requests_to_serve_;
    std::chrono::milliseconds response_delay_;
    std::string request_;
    std::atomic_bool received_{false};
    std::atomic_bool request_started_{false};
    std::atomic_size_t connection_count_{0};
    std::shared_ptr<tcp::socket> socket_;
    std::jthread thread_;
};

enum class WriteFault { None, CancelFinalChunk, ThrowOnBody };

class ProxyRunningServer {
   public:
    explicit ProxyRunningServer(
        std::vector<pulsegate::http::UpstreamEndpoint> upstreams,
        std::optional<pulsegate::http::RateLimitConfig> rate_limit = std::nullopt,
        std::optional<pulsegate::http::ProxyLimits> proxy_limits = std::nullopt,
        WriteFault fault = WriteFault::None)
        : router_(std::make_shared<pulsegate::http::Router>()),
          proxy_(context_.get_executor(), std::move(upstreams),
                 [proxy_limits] {
                     pulsegate::http::ProxyLimits limits;
                     if (proxy_limits) limits = *proxy_limits;
                     if (!proxy_limits) {
                         limits.pool_limits.max_connections = 1;
                         limits.pool_limits.max_idle_connections = 1;
                     }
                     return limits;
                 }()),
          server_(context_, ListenConfig{.host = "127.0.0.1", .port = 0},
                  pulsegate::http::RouterConfig{router_}, {},
                  std::make_shared<pulsegate::http::Observability>(
                      pulsegate::http::LoggerConfig{}, [log = log_](std::string_view line) {
                          std::scoped_lock lock(log->mutex);
                          if (log->first.empty()) log->first = line;
                          log->ready.notify_one();
                      })) {
        const auto add = [this, rate_limit, fault](pulsegate::http::HttpMethod method) {
            router_->add(
                pulsegate::http::Route{
                    .method = method,
                    .pattern = "/proxy/",
                    .name = "proxy",
                    .prefix_match = true,
                    .handler = [proxy = proxy_, fault](
                                   pulsegate::http::RequestContext& request_context,
                                   pulsegate::http::HttpRequest request)
                        -> pulsegate::net::Awaitable<pulsegate::http::HttpResponse> {
                        if (fault != WriteFault::None) {
                            request_context.write_downstream =
                                [fault, write = std::move(request_context.write_downstream)](
                                    std::string bytes) -> pulsegate::net::Awaitable<bool> {
                                if (fault == WriteFault::CancelFinalChunk && bytes == "0\r\n\r\n")
                                    co_return false;
                                if (fault == WriteFault::ThrowOnBody && !bytes.starts_with("HTTP/"))
                                    throw std::runtime_error("simulated write failure");
                                co_return co_await write(std::move(bytes));
                            };
                        }
                        co_return co_await proxy(request_context, std::move(request));
                    }},
                rate_limit);
        };
        add(pulsegate::http::HttpMethod::Get);
        add(pulsegate::http::HttpMethod::Head);
        add(pulsegate::http::HttpMethod::Post);
        server_.start();
        thread_ = std::jthread([this] { context_.run(); });
    }

    void startSecondWorker() {
        second_worker_ = std::jthread([this] { context_.run(); });
    }

    ~ProxyRunningServer() {
        proxy_.stop();
        server_.stop();
        if (thread_.joinable()) thread_.join();
    }
    [[nodiscard]] tcp::endpoint endpoint() const {
        return server_.localEndpoint();
    }
    template <typename Handler>
    void beginDrain(std::chrono::milliseconds grace, Handler&& handler) {
        asio::post(context_, [this, grace, handler = std::forward<Handler>(handler)]() mutable {
            server_.beginDrain(grace, std::move(handler));
        });
    }

    std::string firstLog() const {
        std::unique_lock lock(log_->mutex);
        log_->ready.wait_for(lock, std::chrono::seconds(2), [&] { return !log_->first.empty(); });
        return log_->first;
    }
    std::string metrics() const {
        return server_.observability()->renderPrometheus();
    }
    pulsegate::http::EndpointHealth health(
        const pulsegate::http::UpstreamEndpoint& endpoint) const {
        return proxy_.health()->snapshot()->endpoints.at(endpoint.host + ":" + endpoint.service);
    }
    void markUnhealthy(const pulsegate::http::UpstreamEndpoint& endpoint) {
        while (health(endpoint).healthy)
            proxy_.health()->recordFailure(endpoint.host + ":" + endpoint.service);
    }
    pulsegate::http::EndpointHealth health() const {
        return proxy_.health()->snapshot()->endpoints.begin()->second;
    }

   private:
    struct Log {
        std::mutex mutex;
        std::condition_variable ready;
        std::string first;
    };
    std::shared_ptr<Log> log_ = std::make_shared<Log>();
    asio::io_context context_;
    std::shared_ptr<pulsegate::http::Router> router_;
    pulsegate::http::ReverseProxy proxy_;
    HttpServer server_;
    std::jthread thread_;
    std::jthread second_worker_;
};

SessionLimits shortTimeoutLimits() {
    SessionLimits limits;
    limits.header_timeout = std::chrono::milliseconds(30);
    limits.body_timeout = std::chrono::milliseconds(30);
    limits.idle_timeout = std::chrono::milliseconds(30);
    return limits;
}

boost::system::error_code waitForClose(tcp::socket& socket) {
    std::array<char, 64> storage{};
    boost::system::error_code error;
    [[maybe_unused]] const auto count = socket.read_some(asio::buffer(storage), error);
    return error;
}

template <typename Predicate>
bool waitUntil(Predicate&& predicate) {
    for (int attempt = 0; attempt < 1000; ++attempt) {
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return predicate();
}

bool hasUpstreamSample(std::string_view text, std::string_view label, std::string_view port = {}) {
    const auto family = label.starts_with("state=") ? "pulsegate_circuit_state{"
                                                    : "pulsegate_upstream_requests_total{";
    const auto prefix = std::string(family) + std::string(label) + ",upstream=\"";
    const auto suffix = std::string(port) + "\"} 1";
    while (!text.empty()) {
        const auto end = text.find('\n');
        const auto line = text.substr(0, end);
        if (line.starts_with(prefix) && line.ends_with(suffix)) return true;
        if (end == std::string_view::npos) break;
        text.remove_prefix(end + 1);
    }
    return false;
}

class ResponseReader {
   public:
    explicit ResponseReader(tcp::socket& socket) : socket_(socket) {}

    std::string readResponse() {
        const auto header_end = waitForHeader();
        if (pending_.find("Transfer-Encoding: chunked\r\n") < header_end) {
            for (;;) {
                const auto marker = pending_.find("0\r\n\r\n", header_end + 4);
                if (marker != std::string::npos) {
                    auto response = pending_.substr(0, marker + 5);
                    pending_.erase(0, marker + 5);
                    return response;
                }
                readMore();
            }
        }
        const auto content_length = contentLength(header_end);
        const auto response_size = header_end + 4 + content_length;
        while (pending_.size() < response_size) {
            readMore();
        }

        auto response = pending_.substr(0, response_size);
        pending_.erase(0, response_size);
        return response;
    }

   private:
    std::size_t waitForHeader() {
        for (;;) {
            const auto header_end = pending_.find("\r\n\r\n");
            if (header_end != std::string::npos) {
                return header_end;
            }
            readMore();
        }
    }

    std::size_t contentLength(std::size_t header_end) const {
        constexpr std::string_view kContentLength = "Content-Length: ";
        const auto position = pending_.find(kContentLength);
        if (position == std::string::npos || position >= header_end) {
            throw std::runtime_error("HTTP response is missing Content-Length");
        }
        const auto value_begin = position + kContentLength.size();
        const auto value_end = pending_.find("\r\n", value_begin);
        if (value_end == std::string::npos || value_end > header_end) {
            throw std::runtime_error("HTTP response has an invalid Content-Length line");
        }

        std::size_t length = 0;
        const auto [end, error] =
            std::from_chars(pending_.data() + value_begin, pending_.data() + value_end, length);
        if (error != std::errc{} || end != pending_.data() + value_end) {
            throw std::runtime_error("HTTP response has a non-numeric Content-Length");
        }
        return length;
    }

    void readMore() {
        std::array<char, 1024> storage{};
        boost::system::error_code error;
        const auto count = socket_.read_some(asio::buffer(storage), error);
        pending_.append(storage.data(), count);
        if (error) {
            throw boost::system::system_error(error, "read asynchronous HTTP response");
        }
    }

    tcp::socket& socket_;
    std::string pending_;
};

template <typename Server>
std::string exchange(Server& server, const std::vector<std::string_view>& fragments) {
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    for (const auto fragment : fragments) {
        asio::write(client, asio::buffer(fragment));
    }

    ResponseReader reader(client);
    return reader.readResponse();
}

void updateMaximum(std::atomic_int& maximum, int value) {
    auto observed = maximum.load(std::memory_order_relaxed);
    while (observed < value &&
           !maximum.compare_exchange_weak(observed, value, std::memory_order_relaxed)) {
    }
}

// Loopback-only application fixture: construct the redirect from the
// authority/proto that actually arrived, as Rails URL generation does.
// Two instances have independent listeners and request records.
class RedirectingUpstream {
   public:
    RedirectingUpstream()
        : server_(1, [this](const pulsegate::http::HttpRequest& request) {
              const auto host = request.headers.get("x-forwarded-host")
                                    .value_or(request.headers.get("host").value_or(""));
              const auto scheme = request.headers.get("x-forwarded-proto").value_or("http");
              pulsegate::http::HttpResponse response;
              response.status_code = 302;
              response.reason = "Found";
              response.close_connection = true;
              response.headers.add("Location",
                                   std::string(scheme) + "://" + std::string(host) + "/my/page");
              response.headers.add("X-Forwarded-Host", "fixture-response");
              std::scoped_lock lock(mutex_);
              requests_.push_back(request);
              return response;
          }) {}

    [[nodiscard]] pulsegate::http::UpstreamEndpoint endpoint() const {
        return {.host = "127.0.0.1", .service = std::to_string(server_.endpoint().port())};
    }
    [[nodiscard]] std::vector<pulsegate::http::HttpRequest> requests() const {
        std::scoped_lock lock(mutex_);
        return requests_;
    }

   private:
    mutable std::mutex mutex_;
    std::vector<pulsegate::http::HttpRequest> requests_;
    MultiThreadedRunningServer server_;
};

TEST(AsyncHttpServerTest, ConfiguredPublicAuthorityPreservesRedirectAcrossTwoUpstreams) {
    RedirectingUpstream a;
    RedirectingUpstream b;
    pulsegate::http::ProxyLimits limits;
    limits.public_authority = "gateway.test:3000";
    ProxyRunningServer gateway({a.endpoint(), b.endpoint()}, std::nullopt, limits);

    // Rejection must occur before selecting a backend or opening a connection.
    const auto rejected = exchange(gateway, {"POST /proxy/login HTTP/1.1\r\n"
                                             "Host: evil.test:3000\r\n"
                                             "X-Forwarded-Host: gateway.test:3000\r\n"
                                             "Content-Length: 0\r\nConnection: close\r\n\r\n"});
    EXPECT_TRUE(rejected.starts_with("HTTP/1.1 400 "));
    EXPECT_NE(gateway.firstLog().find("invalid_authority"), std::string::npos);
    EXPECT_TRUE(a.requests().empty());
    EXPECT_TRUE(b.requests().empty());

    constexpr std::string_view login =
        "POST /proxy/login HTTP/1.1\r\nHost: Gateway.TEST:3000\r\n"
        "Forwarded: host=evil.test;proto=https\r\n"
        "X-Forwarded-Host: evil.test\r\nX-FORWARDED-HOST: second.test\r\n"
        "X-Forwarded-Port: 443\r\nX-Forwarded-Proto: https\r\n"
        "X-Forwarded-Ssl: on\r\nX-Forwarded-Scheme: https\r\n"
        "X-Forwarded-Protocol: https\r\nX-Remove: no\r\n"
        "X_Forwarded_Host: evil.test\r\nX-Forwarded_Host: other.test\r\n"
        "X_Forwarded_Proto: https\r\nX_Forwarded_For: spoof\r\n"
        "X_Request_Id: spoof\r\n"
        "X-Application-Context: keep\r\nX_Private_Context: keep-underscore\r\n"
        "Content-Length: 0\r\n"
        "Connection: close, X-Forwarded-Host, X-Remove\r\n\r\n";
    for (std::size_t i = 0; i < 2; ++i) {
        const auto response = exchange(gateway, {login});
        EXPECT_TRUE(response.starts_with("HTTP/1.1 302 "));
        EXPECT_NE(response.find("location: http://gateway.test:3000/my/page\r\n"),
                  std::string::npos);
        EXPECT_NE(response.find("x-forwarded-host: fixture-response\r\n"), std::string::npos);
        EXPECT_EQ(a.requests().size(), 1U);
        EXPECT_EQ(b.requests().size(), i);
    }
    for (const auto* upstream : {&a, &b}) {
        const auto requests = upstream->requests();
        ASSERT_EQ(requests.size(), 1U);
        const auto& request = requests.front();
        EXPECT_EQ(request.method, pulsegate::http::HttpMethod::Post);
        EXPECT_EQ(request.target, "/proxy/login");
        ASSERT_EQ(request.headers.values("host").size(), 1U);
        EXPECT_EQ(*request.headers.get("host"), "127.0.0.1:" + upstream->endpoint().service);
        EXPECT_EQ(request.headers.values("x-forwarded-host"),
                  std::vector<std::string_view>{"gateway.test:3000"});
        ASSERT_TRUE(request.headers.get("x-forwarded-proto"));
        EXPECT_EQ(*request.headers.get("x-forwarded-proto"), "http");
        EXPECT_FALSE(request.headers.contains("forwarded"));
        EXPECT_FALSE(request.headers.contains("x-forwarded-port"));
        EXPECT_FALSE(request.headers.contains("x-forwarded-ssl"));
        EXPECT_FALSE(request.headers.contains("x-forwarded-scheme"));
        EXPECT_FALSE(request.headers.contains("x-forwarded-protocol"));
        EXPECT_FALSE(request.headers.contains("x-remove"));
        for (const auto name : {"x_forwarded_host", "x-forwarded_host", "x_forwarded_proto",
                                "x_forwarded_for", "x_request_id"}) {
            EXPECT_FALSE(request.headers.contains(name));
        }
        ASSERT_TRUE(request.headers.get("x_private_context"));
        EXPECT_EQ(*request.headers.get("x_private_context"), "keep-underscore");
        ASSERT_TRUE(request.headers.get("x-application-context"));
        EXPECT_EQ(*request.headers.get("x-application-context"), "keep");
    }
}

TEST(AsyncHttpServerTest, DefaultProxyStillUsesSelectedEndpointHost) {
    RedirectingUpstream a;
    RedirectingUpstream b;
    ProxyRunningServer gateway({a.endpoint(), b.endpoint()});
    constexpr std::string_view login =
        "POST /proxy/login HTTP/1.1\r\nHost: unconfigured.test\r\n"
        "X-Forwarded-Host: evil.test\r\nForwarded: host=evil.test\r\n"
        "X_Forwarded_Host: evil.test\r\nX-Forwarded_Host: other.test\r\n"
        "X_Forwarded_Proto: https\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
    for (const auto* upstream : {&a, &b}) {
        const auto response = exchange(gateway, {login});
        EXPECT_TRUE(response.starts_with("HTTP/1.1 302 "));
        EXPECT_NE(response.find("location: http://127.0.0.1:" + upstream->endpoint().service +
                                "/my/page\r\n"),
                  std::string::npos);
        const auto requests = upstream->requests();
        ASSERT_EQ(requests.size(), 1U);
        EXPECT_EQ(requests.front().headers.values("x-forwarded-host").size(), 0U);
        EXPECT_FALSE(requests.front().headers.contains("forwarded"));
        EXPECT_FALSE(requests.front().headers.contains("x_forwarded_host"));
        EXPECT_FALSE(requests.front().headers.contains("x-forwarded_host"));
        EXPECT_FALSE(requests.front().headers.contains("x_forwarded_proto"));
    }
}

TEST(AsyncHttpServerTest, ServesHealthEndpoint) {
    RunningServer server;

    const auto response = exchange(server, {kHealthRequest});

    EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    EXPECT_NE(response.find("Content-Length: 3\r\n"), std::string::npos);
    EXPECT_TRUE(response.ends_with("\r\n\r\nok\n"));
}

TEST(AsyncHttpServerTest, AcceptsFragmentedRequest) {
    RunningServer server;

    const auto response = exchange(server, {"GET /healthz HTTP/1.1\r\nHo", "st: local",
                                            "host\r\nConnection: close\r\n", "\r\n"});

    EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
}

TEST(AsyncHttpServerTest, MapsParserFailuresToClosingHttpErrors) {
    RunningServer server;

    const auto response = exchange(server, {"GET /healthz HTTP/1.1\r\n\r\n"});

    EXPECT_NE(response.find("HTTP/1.1 400 Bad Request\r\n"), std::string::npos);
    EXPECT_NE(response.find("Connection: close\r\n"), std::string::npos);
}

TEST(AsyncHttpServerTest, ReturnsMethodNotAllowedForUnsupportedRouteMethod) {
    RunningServer server;

    const auto response = exchange(
        server, {"POST /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"});

    EXPECT_NE(response.find("HTTP/1.1 405 Method Not Allowed\r\n"), std::string::npos);
    EXPECT_NE(response.find("allow: GET, HEAD\r\n"), std::string::npos);
}

TEST(AsyncHttpServerTest, ProcessesPipelinedKeepAliveRequestsInOrder) {
    RunningServer server;
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer("GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n"
                                     "GET /healthz HTTP/1.1\r\nHost: localhost\r\n"
                                     "Connection: close\r\n\r\n"));

    ResponseReader reader(client);
    const auto first = reader.readResponse();
    const auto second = reader.readResponse();

    EXPECT_NE(first.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    EXPECT_NE(second.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    EXPECT_TRUE(first.ends_with("\r\n\r\nok\n"));
    EXPECT_TRUE(second.ends_with("\r\n\r\nok\n"));
}

TEST(AsyncHttpServerTest, SlowClientDoesNotBlockAnotherConnection) {
    RunningServer server;
    asio::io_context slow_context;
    tcp::socket slow_client(slow_context);
    slow_client.connect(server.endpoint());
    asio::write(slow_client, asio::buffer("G"));

    const auto response = exchange(server, {kHealthRequest});
    EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);

    slow_client.close();
}

TEST(AsyncHttpServerTest, HandlesOneHundredConnectionsOnOneEventLoopThread) {
    constexpr std::size_t kConnectionCount = 100;
    RunningServer server;
    asio::io_context client_context;
    std::vector<tcp::socket> clients;
    clients.reserve(kConnectionCount);

    for (std::size_t index = 0; index < kConnectionCount; ++index) {
        clients.emplace_back(client_context);
        clients.back().connect(server.endpoint());
        asio::write(clients.back(), asio::buffer(kHealthRequest));
    }

    for (auto& client : clients) {
        ResponseReader reader(client);
        const auto response = reader.readResponse();
        EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    }
}

TEST(AsyncHttpServerTest, ToleratesClientClosingBeforeResponseRead) {
    RunningServer server;
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer(kHealthRequest));
    client.set_option(asio::socket_base::linger(true, 0));
    client.close();

    const auto response = exchange(server, {kHealthRequest});
    EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
}

TEST(AsyncHttpServerTest, StopCancelsPendingAccept) {
    RunningServer server;
    const auto endpoint = server.endpoint();
    server.stopAndJoin();

    asio::io_context client_context;
    tcp::socket client(client_context);
    boost::system::error_code error;
    client.connect(endpoint, error);

    EXPECT_TRUE(error);
}

TEST(AsyncHttpServerTest, OperationsWaitUntilIoContextRuns) {
    asio::io_context server_context(1);
    HttpServer server(server_context, ListenConfig{.host = "127.0.0.1", .port = 0});
    const auto endpoint = server.localEndpoint();
    server.start();

    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(endpoint);
    asio::write(client, asio::buffer(kHealthRequest));
    client.non_blocking(true);
    std::array<char, 1> byte{};
    boost::system::error_code read_error;
    client.read_some(asio::buffer(byte), read_error);
    EXPECT_EQ(read_error, asio::error::would_block);

    std::jthread server_thread([&server_context] { server_context.run(); });
    client.non_blocking(false);
    ResponseReader reader(client);
    const auto response = reader.readResponse();
    EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);

    server.stop();
    server_thread.join();
}

TEST(AsyncHttpServerTest, ReclaimsSlowIncompleteHeaderWithHeaderTimeout) {
    RunningServer server(shortTimeoutLimits());
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer("GET /healthz HTTP/1.1\r\nHo"));

    EXPECT_TRUE(waitForClose(client));
    EXPECT_TRUE(
        waitUntil([&server] { return server.closedCount(StopReason::HeaderTimeout) == 1U; }));
    EXPECT_EQ(server.connectionCount(), 0U);
}

TEST(AsyncHttpServerTest, ReclaimsIncompleteBodyWithBodyTimeout) {
    RunningServer server(shortTimeoutLimits());
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer("POST /healthz HTTP/1.1\r\nHost: localhost\r\n"
                                     "Content-Length: 4\r\n\r\nx"));

    EXPECT_TRUE(waitForClose(client));
    EXPECT_TRUE(waitUntil([&server] { return server.closedCount(StopReason::BodyTimeout) == 1U; }));
    EXPECT_EQ(server.connectionCount(), 0U);
}

TEST(AsyncHttpServerTest, ReclaimsKeepAliveConnectionWithIdleTimeout) {
    RunningServer server(shortTimeoutLimits());
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    constexpr std::string_view request = "GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n";
    asio::write(client, asio::buffer(request));

    ResponseReader reader(client);
    EXPECT_NE(reader.readResponse().find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    EXPECT_TRUE(waitForClose(client));
    EXPECT_TRUE(waitUntil([&server] { return server.closedCount(StopReason::IdleTimeout) == 1U; }));
    EXPECT_EQ(server.connectionCount(), 0U);
}

TEST(AsyncHttpServerTest, StopWinsOverPendingTimeoutAndClosesOnlyOnce) {
    RunningServer server(shortTimeoutLimits());
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer("GET /healthz HTTP/1.1\r\nHo"));
    ASSERT_TRUE(waitUntil([&server] { return server.connectionCount() == 1U; }));

    server.stop();
    EXPECT_TRUE(waitForClose(client));
    EXPECT_TRUE(
        waitUntil([&server] { return server.closedCount(StopReason::ServerShutdown) == 1U; }));
    EXPECT_EQ(server.connectionCount(), 0U);
    EXPECT_EQ(server.closedCount(StopReason::HeaderTimeout), 0U);
}

TEST(AsyncHttpServerTest, EnforcesConnectionLimitAndRecordsResourceRejection) {
    auto limits = shortTimeoutLimits();
    limits.max_connections = 1;
    RunningServer server(limits);
    asio::io_context client_context;
    tcp::socket first(client_context);
    tcp::socket second(client_context);
    first.connect(server.endpoint());
    asio::write(first, asio::buffer("G"));
    ASSERT_TRUE(waitUntil([&server] { return server.connectionCount() == 1U; }));
    second.connect(server.endpoint());

    EXPECT_TRUE(waitForClose(second));
    EXPECT_EQ(server.connectionCount(), 1U);
    EXPECT_EQ(server.closedCount(StopReason::ResourceLimit), 1U);
    first.close();
}

TEST(AsyncHttpServerTest, ServesDefaultAsyncRoutesAndSplitEchoBody) {
    RunningServer server;

    const auto live =
        exchange(server, {"GET /livez HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"});
    EXPECT_TRUE(live.ends_with("\r\n\r\nalive\n"));
    EXPECT_NE(live.find("x-request-id: "), std::string::npos);

    const auto version = exchange(
        server, {"GET /api/version HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"});
    EXPECT_NE(version.find("2.1.0\n"), std::string::npos);

    const auto metrics =
        exchange(server, {"GET /metrics HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"});
    EXPECT_NE(metrics.find("\npulsegate_ready 1\n"), std::string::npos);
    EXPECT_NE(metrics.find("# TYPE pulsegate_rate_limit_requests_total counter\n"),
              std::string::npos);
    EXPECT_NE(metrics.find("# TYPE pulsegate_http_requests_total counter\n"), std::string::npos);
    EXPECT_NE(metrics.find("pulsegate_accepted_connections_total "), std::string::npos);
    EXPECT_NE(metrics.find("pulsegate_logs_dropped_total 0\n"), std::string::npos);
    EXPECT_NE(metrics.find("content-type: text/plain; version=0.0.4\r\n"), std::string::npos);

    const auto echo =
        exchange(server, {"POST /echo HTTP/1.1\r\nHost: localhost\r\nContent-Length: 11\r\n",
                          "Connection: close\r\n\r\nhello ", "world"});
    EXPECT_TRUE(echo.ends_with("\r\n\r\nhello world"));
}

TEST(AsyncHttpServerTest, ProxiesFragmentedChunkedResponseAndRewritesHeaders) {
    MockUpstream upstream(
        {"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: keep-alive\r\n",
         "X-Cache: HIT\r\nCache-Control: no-store\r\nX-Upstream: "
         "yes\r\n\r\n5\r\nhello\r\n1\r\n!\r\n0\r\n\r\n"});
    const auto endpoint = upstream.endpoint();
    ProxyRunningServer gateway({pulsegate::http::UpstreamEndpoint{
        .host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}});

    const auto response = exchange(
        gateway, {"GET /proxy/resource HTTP/1.1\r\nHost: ignored\r\nConnection: close, X-Remove\r\n"
                  "X-Remove: should-not-pass\r\n\r\n"});

    EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    EXPECT_NE(response.find("Transfer-Encoding: chunked\r\n"), std::string::npos);
    EXPECT_EQ(response.find("x-cache:"), std::string::npos);
    EXPECT_NE(response.find("cache-control: no-store\r\n"), std::string::npos);
    EXPECT_NE(response.find("x-upstream: yes\r\n"), std::string::npos);
    EXPECT_EQ(response.find("transfer-encoding:"), std::string::npos);
    EXPECT_TRUE(response.ends_with("\r\n\r\n6\r\nhello!\r\n0\r\n\r\n"));
    EXPECT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
    EXPECT_NE(upstream.request().find("X-Request-Id: "), std::string::npos);
    EXPECT_NE(upstream.request().find("X-Forwarded-For: 127.0.0.1"), std::string::npos);
    EXPECT_EQ(upstream.request().find("x-remove:"), std::string::npos);
}

TEST(AsyncHttpServerTest, ProxiesCompletePostBodyAndRoundRobinsUpstreams) {
    MockUpstream first({"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nA"});
    MockUpstream second({"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nB"});
    const auto first_endpoint = first.endpoint();
    const auto second_endpoint = second.endpoint();
    ProxyRunningServer gateway({{.host = first_endpoint.address().to_string(),
                                 .service = std::to_string(first_endpoint.port())},
                                {.host = second_endpoint.address().to_string(),
                                 .service = std::to_string(second_endpoint.port())}});

    const auto first_response =
        exchange(gateway, {"POST /proxy/orders HTTP/1.1\r\nHost: demo\r\n"
                           "Content-Length: 11\r\nConnection: close\r\n\r\nhello ",
                           "world"});
    const auto second_response = exchange(
        gateway, {"GET /proxy/orders HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n"});

    EXPECT_TRUE(first_response.ends_with("\r\n\r\nA"));
    EXPECT_TRUE(second_response.ends_with("\r\n\r\nB"));
    EXPECT_TRUE(waitUntil([&first] { return first.received(); }));
    EXPECT_TRUE(waitUntil([&second] { return second.received(); }));
    EXPECT_TRUE(first.request().ends_with("\r\n\r\nhello world"));
    EXPECT_TRUE(second.request().starts_with("GET /proxy/orders HTTP/1.1\r\n"));
}

// One GET per connection. Stopping the context also interrupts an outstanding
// accept when a broken proxy fails to send the expected number of requests.
class ClosingUpstream {
   public:
    enum class Mode {
        Complete,
        Drop,
        Truncate,
        BeforeTimeout,
        AfterTimeout,
        HoldBody,
        LargeBody,
        Surplus
    };
    explicit ClosingUpstream(Mode mode = Mode::Complete) {
        asio::co_spawn(context_, serve(mode), asio::detached);
        worker_ = std::jthread([this] { context_.run(); });
    }

    ~ClosingUpstream() {
        context_.stop();
        worker_.join();
    }

    pulsegate::http::UpstreamEndpoint endpoint() const {
        return {.host = "127.0.0.1", .service = std::to_string(port_)};
    }

    void release() {
        asio::post(context_, [this] { gate_.expires_at(std::chrono::steady_clock::now()); });
    }

    std::atomic_size_t connections{0};
    std::atomic_bool reused_surplus_socket{false};

   private:
    asio::awaitable<void> serve(Mode mode) {
        for (;;) {
            auto socket = co_await acceptor_.async_accept(asio::use_awaitable);
            std::string request;
            co_await asio::async_read_until(socket, asio::dynamic_buffer(request), "\r\n\r\n",
                                            asio::use_awaitable);
            if (mode == Mode::Surplus && connections.load() == 0) {
                ++connections;
                constexpr std::string_view wire =
                    "HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nAextra";
                co_await asio::async_write(socket, asio::buffer(wire), asio::use_awaitable);
                // Keep it open until the gateway retires it; do not use peer-close
                // to make a potentially dirty lease look like a clean reconnect.
                std::array<char, 1> byte;
                boost::system::error_code ec;
                reused_surplus_socket =
                    (co_await socket.async_read_some(
                        asio::buffer(byte), asio::redirect_error(asio::use_awaitable, ec))) != 0;
                continue;
            }
            if (mode == Mode::LargeBody && connections.load() == 0) {
                ++connections;
                const std::string large = "HTTP/1.1 200 OK\r\nContent-Length: 8388608\r\n\r\n" +
                                          std::string(8388608, 'x');
                boost::system::error_code ignored;
                co_await asio::async_write(socket, asio::buffer(large),
                                           asio::redirect_error(asio::use_awaitable, ignored));
                continue;
            }
            if (mode == Mode::Drop) {
                ++connections;
                continue;
            }
            const bool truncate = ++connections == 1 && mode != Mode::Complete;
            const std::string_view response =
                truncate ? "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n"
                         : "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK";
            if (!truncate || mode != Mode::BeforeTimeout)
                co_await asio::async_write(socket, asio::buffer(response), asio::use_awaitable);
            if (truncate) {
                boost::system::error_code ignored;
                co_await gate_.async_wait(asio::redirect_error(asio::use_awaitable, ignored));
                if (mode == Mode::HoldBody)
                    co_await asio::async_write(socket, asio::buffer("OK", 2), asio::use_awaitable);
            }
        }
    }

    asio::io_context context_;
    tcp::acceptor acceptor_{context_, tcp::endpoint(asio::ip::make_address("127.0.0.1"), 0)};
    const unsigned short port_ = acceptor_.local_endpoint().port();
    asio::steady_timer gate_{context_, std::chrono::steady_clock::time_point::max()};
    std::jthread worker_;
};

constexpr std::string_view kPoolRequest =
    "GET /proxy/item HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n";

// Read through the peer's EOF (the request asks to close), not just through
// the advertised message length: even one extra byte must fail wire equality.
std::string fullProxyWire(ProxyRunningServer& gateway) {
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string wire;
    boost::system::error_code ec;
    asio::read(client, asio::dynamic_buffer(wire), ec);
    EXPECT_EQ(ec, asio::error::eof);
    return wire;
}

TEST(AsyncHttpServerTest, CanonicalFixedLengthAndConnectionNominatedFallback) {
    for (bool nominated : {false, true}) {
        for (const std::string body : {"", "ab"}) {
            SCOPED_TRACE(body.size());
            SCOPED_TRACE(nominated);
            std::string head = "HTTP/1.1 200 OK\r\nConnection: X-Hop\r\nX-Hop: drop\r\n";
            if (nominated) head += "Connection: cOnTeNt-LeNgTh\r\n";
            head += "Content-Length: 00" + std::to_string(body.size()) + "\r\n\r\n";
            MockUpstream upstream({head + body});
            ProxyRunningServer gateway(
                {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}});
            const auto response = fullProxyWire(gateway);
            const auto end = response.find("\r\n\r\n");
            ASSERT_NE(end, std::string::npos);
            EXPECT_TRUE(response.starts_with("HTTP/1.1 200 "));
            EXPECT_EQ(response.find("x-hop:"), std::string::npos);
            EXPECT_EQ(response.find("content-length:"), std::string::npos);
            if (nominated) {
                EXPECT_EQ(response.find("Content-Length:"), std::string::npos);
                EXPECT_LT(response.find("Transfer-Encoding: chunked\r\n"), end);
                EXPECT_EQ(response.substr(end + 4),
                          body.empty() ? "0\r\n\r\n" : "2\r\nab\r\n0\r\n\r\n");
            } else {
                const auto pos = response.find("Content-Length: ");
                ASSERT_LT(pos, end);
                EXPECT_EQ(response.find("Content-Length: ", pos + 1), std::string::npos);
                EXPECT_LT(response.find("Content-Length: " + std::to_string(body.size()) + "\r\n"),
                          end);
                EXPECT_EQ(response.find("Transfer-Encoding:"), std::string::npos);
                EXPECT_EQ(response.substr(end + 4), body);
            }
        }
    }
}

TEST(AsyncHttpServerTest, FixedLengthKeepAliveStartsNextResponseAtStatusLine) {
    MockUpstream empty({"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"});
    MockUpstream next({"HTTP/1.1 201 Created\r\nContent-Length: 3\r\n\r\nend"});
    ProxyRunningServer gateway(
        {{.host = "127.0.0.1", .service = std::to_string(empty.endpoint().port())},
         {.host = "127.0.0.1", .service = std::to_string(next.endpoint().port())}});
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    ResponseReader reader(client);  // Retain any unexpected read-ahead between responses.
    constexpr std::string_view first_request =
        "GET /proxy/item HTTP/1.1\r\nHost: demo\r\nConnection: keep-alive\r\n\r\n";
    asio::write(client, asio::buffer(first_request));
    const auto first = reader.readResponse();
    ASSERT_TRUE(first.starts_with("HTTP/1.1 200 OK\r\n"));
    ASSERT_NE(first.find("Content-Length: 0\r\n"), std::string::npos);
    ASSERT_NE(first.find("Connection: keep-alive\r\n"), std::string::npos);
    ASSERT_TRUE(first.ends_with("\r\n\r\n"));
    asio::write(client, asio::buffer(kPoolRequest));
    const auto second = reader.readResponse();
    EXPECT_TRUE(second.starts_with("HTTP/1.1 201 Created\r\n"));
    EXPECT_NE(second.find("Content-Length: 3\r\n"), std::string::npos);
    EXPECT_TRUE(second.ends_with("\r\n\r\nend"));
    EXPECT_EQ(waitForClose(client), asio::error::eof);
}

TEST(AsyncHttpServerTest, SpecialStatusUsesExistingFraming) {
    for (const auto status : {"205 Reset Content", "700 Unrecognized"}) {
        SCOPED_TRACE(status);
        MockUpstream upstream(
            {std::string("HTTP/1.1 ") + status + "\r\nContent-Length: 0\r\n\r\n"});
        ProxyRunningServer gateway(
            {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}});
        const auto wire = fullProxyWire(gateway);
        EXPECT_TRUE(wire.starts_with(std::string("HTTP/1.1 ") + status + "\r\n"));
        EXPECT_NE(wire.find("Transfer-Encoding: chunked\r\n"), std::string::npos);
        EXPECT_EQ(wire.find("Content-Length:"), std::string::npos);
        EXPECT_TRUE(wire.ends_with("\r\n\r\n0\r\n\r\n"));
    }
}

TEST(AsyncHttpServerTest, RejectsInvalidFixedFramingBeforeCommitting) {
    for (const auto fields : {"Content-Length: 2\r\nContent-Length: 2\r\n",
                              "Content-Length: 2\r\nTransfer-Encoding: chunked\r\n",
                              "Content-Length: 2x\r\n", "Content-Length: 1048577\r\n"}) {
        SCOPED_TRACE(fields);
        MockUpstream upstream({std::string("HTTP/1.1 200 OK\r\n") + fields + "\r\n"});
        ProxyRunningServer gateway(
            {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}});
        const auto wire = fullProxyWire(gateway);
        EXPECT_TRUE(wire.starts_with("HTTP/1.1 502 "));
        EXPECT_EQ(wire.find("HTTP/1.1 200"), std::string::npos);
        EXPECT_TRUE(wire.ends_with("\r\n\r\nbad gateway\n"));
    }
}

TEST(AsyncHttpServerTest, TruncatedFixedBodyNeverPadsOrAppendsAnError) {
    MockUpstream upstream({"HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\nab"}, 1,
                          std::chrono::milliseconds(0), true);
    ProxyRunningServer gateway(
        {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}});
    const auto wire = fullProxyWire(gateway);
    const auto end = wire.find("\r\n\r\n");
    ASSERT_NE(end, std::string::npos);
    EXPECT_TRUE(wire.starts_with("HTTP/1.1 200 "));
    EXPECT_LT(wire.find("Content-Length: 8\r\n"), end);
    EXPECT_EQ(wire.substr(end + 4), "ab");
    EXPECT_NE(gateway.firstLog().find("\"outcome\":\"truncated\""), std::string::npos);
}

TEST(AsyncHttpServerTest, DiscardsSurplusFixedBytesBeforeTheNextLease) {
    ClosingUpstream upstream(ClosingUpstream::Mode::Surplus);
    ProxyRunningServer gateway({upstream.endpoint()});
    for (const auto expected : {"A", "OK"}) {
        const auto wire = fullProxyWire(gateway);
        const auto end = wire.find("\r\n\r\n");
        ASSERT_NE(end, std::string::npos);
        EXPECT_TRUE(wire.starts_with("HTTP/1.1 200 "));
        EXPECT_EQ(wire.substr(end + 4), expected);
    }
    EXPECT_EQ(upstream.connections.load(), 2U);
    EXPECT_FALSE(upstream.reused_surplus_socket.load());
}

TEST(AsyncHttpServerTest, FailoverReplaysGetOrHeadOnceAndSettlesBothEndpoints) {
    for (bool head : {false, true}) {
        ClosingUpstream a(ClosingUpstream::Mode::Drop);
        ClosingUpstream b;
        pulsegate::http::ProxyLimits limits;
        limits.circuit_breaker.failure_threshold = 1;
        limits.max_in_flight_requests = 1;
        ProxyRunningServer gateway({a.endpoint(), b.endpoint()}, std::nullopt, limits);
        gateway.startSecondWorker();
        if (head) {
            asio::io_context io;
            tcp::socket client(io);
            client.connect(gateway.endpoint());
            constexpr std::string_view request =
                "HEAD /proxy/item HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n";
            asio::write(client, asio::buffer(request));
            std::string bytes;
            const auto end = asio::read_until(client, asio::dynamic_buffer(bytes), "\r\n\r\n");
            EXPECT_TRUE(bytes.starts_with("HTTP/1.1 200 "));
            EXPECT_NE(bytes.find("Content-Length: 2\r\n"), std::string::npos);
            EXPECT_EQ(bytes.size(), end);
            EXPECT_EQ(waitForClose(client), asio::error::eof);
        } else {
            const auto response = exchange(gateway, {kPoolRequest});
            EXPECT_TRUE(response.starts_with("HTTP/1.1 200 "));
            EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
        }
        // The client can drain the final frame before per-attempt metrics are published.
        EXPECT_NE(gateway.firstLog().find(b.endpoint().service + "\""), std::string::npos);
        EXPECT_EQ(a.connections.load(), 1U);
        EXPECT_EQ(b.connections.load(), 1U);
        EXPECT_EQ(gateway.health(a.endpoint()).consecutive_failures, 1U);
        EXPECT_EQ(gateway.health(b.endpoint()).consecutive_successes, 1U);
        const auto metrics = gateway.metrics();
        EXPECT_TRUE(hasUpstreamSample(metrics, "state=\"open\"", a.endpoint().service));
        EXPECT_TRUE(hasUpstreamSample(metrics, "result=\"truncated\"", a.endpoint().service));
        EXPECT_TRUE(hasUpstreamSample(metrics, "result=\"success\"", b.endpoint().service));
        EXPECT_NE(metrics.find("pulsegate_proxy_duration_seconds_count 1\n"), std::string::npos);
    }
}

TEST(AsyncHttpServerTest, FailoverNeverReplaysPostOrCommittedResponse) {
    for (bool post : {true, false}) {
        ClosingUpstream a(post ? ClosingUpstream::Mode::Drop : ClosingUpstream::Mode::Truncate);
        ClosingUpstream b;
        ProxyRunningServer gateway({a.endpoint(), b.endpoint()});
        if (post) {
            const auto response =
                exchange(gateway, {"POST /proxy/item HTTP/1.1\r\nHost: demo\r\nContent-Length: "
                                   "1\r\nConnection: close\r\n\r\nx"});
            EXPECT_TRUE(response.starts_with("HTTP/1.1 502 "));
        } else {
            asio::io_context io;
            tcp::socket client(io);
            client.connect(gateway.endpoint());
            asio::write(client, asio::buffer(kPoolRequest));
            std::string bytes;
            asio::read_until(client, asio::dynamic_buffer(bytes), "\r\n\r\n");
            EXPECT_TRUE(bytes.starts_with("HTTP/1.1 200 "));
            a.release();
            EXPECT_EQ(waitForClose(client), asio::error::eof);
        }
        EXPECT_EQ(a.connections.load(), 1U);
        EXPECT_EQ(b.connections.load(), 0U);
    }
}

TEST(AsyncHttpServerTest, FailoverLeavesComplete503AndMalformedResponseAlone) {
    for (bool malformed : {false, true}) {
        MockUpstream a({malformed ? "invalid status line\r\n\r\n"
                                  : "HTTP/1.1 503 Unavailable\r\nContent-Length: 2\r\n\r\nNO"});
        ClosingUpstream b;
        ProxyRunningServer gateway(
            {{"127.0.0.1", std::to_string(a.endpoint().port())}, b.endpoint()});
        const auto response = exchange(gateway, {kPoolRequest});
        EXPECT_TRUE(response.starts_with(malformed ? "HTTP/1.1 502 " : "HTTP/1.1 503 "));
        EXPECT_EQ(b.connections.load(), 0U);
    }
}

TEST(AsyncHttpServerTest, FailoverPreservesOriginalErrorWhenOnlyBackupIsOpen) {
    ClosingUpstream a(ClosingUpstream::Mode::Drop);
    ClosingUpstream b(ClosingUpstream::Mode::Drop);
    pulsegate::http::ProxyLimits limits;
    limits.circuit_breaker.failure_threshold = 1;
    ProxyRunningServer gateway({a.endpoint(), b.endpoint()}, std::nullopt, limits);
    // POST trips A without retrying. B then fails a GET with no eligible backup.
    EXPECT_TRUE(exchange(gateway, {"POST /proxy/item HTTP/1.1\r\nHost: demo\r\nContent-Length: "
                                   "0\r\nConnection: close\r\n\r\n"})
                    .starts_with("HTTP/1.1 502 "));
    EXPECT_TRUE(exchange(gateway, {kPoolRequest}).starts_with("HTTP/1.1 502 "));
    EXPECT_TRUE(exchange(gateway, {kPoolRequest}).ends_with("upstream circuit is open\n"));
    EXPECT_EQ(a.connections.load(), 1U);
    EXPECT_EQ(b.connections.load(), 1U);
}

TEST(AsyncHttpServerTest, FailoverSkipsDuplicateAndUnhealthyEndpointsAndStopsAfterTwoAttempts) {
    ClosingUpstream a(ClosingUpstream::Mode::Drop);
    ClosingUpstream b;
    ClosingUpstream c(ClosingUpstream::Mode::Drop);
    ClosingUpstream d;
    ProxyRunningServer gateway(
        {a.endpoint(), a.endpoint(), b.endpoint(), c.endpoint(), d.endpoint()});
    gateway.markUnhealthy(b.endpoint());
    EXPECT_TRUE(exchange(gateway, {kPoolRequest}).starts_with("HTTP/1.1 502 "));
    EXPECT_EQ(a.connections.load(), 1U);
    EXPECT_EQ(b.connections.load(), 0U);
    EXPECT_EQ(c.connections.load(), 1U);
    EXPECT_EQ(d.connections.load(), 0U);
}

TEST(AsyncHttpServerTest, FailoverUsesRemainingTotalDeadlineOnSecondAttempt) {
    using namespace std::chrono_literals;
    ClosingUpstream a(ClosingUpstream::Mode::BeforeTimeout);
    ClosingUpstream b(ClosingUpstream::Mode::BeforeTimeout);
    pulsegate::http::ProxyLimits limits;
    limits.response_timeout = 500ms;
    limits.total_timeout = 700ms;
    ProxyRunningServer gateway({a.endpoint(), b.endpoint()}, std::nullopt, limits);
    const auto start = std::chrono::steady_clock::now();
    EXPECT_TRUE(exchange(gateway, {kPoolRequest}).starts_with("HTTP/1.1 504 "));
    EXPECT_LT(std::chrono::steady_clock::now() - start, 950ms);
    EXPECT_EQ(a.connections.load(), 1U);
    EXPECT_EQ(b.connections.load(), 1U);
    EXPECT_EQ(gateway.health(b.endpoint()).consecutive_failures, 1U);
}

TEST(AsyncHttpServerTest, FailoverBudgetIncludesWaitingForBusyBackupPool) {
    using namespace std::chrono_literals;
    ClosingUpstream a(ClosingUpstream::Mode::BeforeTimeout);
    ClosingUpstream b(ClosingUpstream::Mode::HoldBody);
    pulsegate::http::ProxyLimits limits;
    limits.total_timeout = 300ms;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    limits.pool_limits.acquire_timeout = 2s;
    ProxyRunningServer gateway({a.endpoint(), b.endpoint()}, std::nullopt, limits);
    auto first = std::async(std::launch::async, [&] { return exchange(gateway, {kPoolRequest}); });
    ASSERT_TRUE(waitUntil([&] { return a.connections.load() == 1; }));
    // Occupy B after A starts so its lease outlives the first transaction.
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string bytes;
    asio::read_until(client, asio::dynamic_buffer(bytes), "\r\n\r\n");
    a.release();
    EXPECT_TRUE(first.get().starts_with("HTTP/1.1 504 "));
    EXPECT_EQ(gateway.health(a.endpoint()).consecutive_failures, 1U);
    EXPECT_EQ(a.connections.load(), 1U);
    EXPECT_EQ(b.connections.load(), 1U);
}

TEST(AsyncHttpServerTest, NoBodyResponsesDoNotEmitChunkFraming) {
    for (const auto code : {204, 304}) {
        MockUpstream upstream({"HTTP/1.1 103 Early Hints\r\n\r\nHTTP/1.1 " + std::to_string(code) +
                               " Empty\r\nContent-Length: 7\r\nConnection: close\r\n\r\n"});
        ProxyRunningServer gateway(
            {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}});
        asio::io_context io;
        tcp::socket client(io);
        client.connect(gateway.endpoint());
        asio::write(client, asio::buffer(kPoolRequest));
        std::string bytes;
        const auto end = asio::read_until(client, asio::dynamic_buffer(bytes), "\r\n\r\n");
        EXPECT_TRUE(bytes.starts_with("HTTP/1.1 " + std::to_string(code)));
        EXPECT_EQ(bytes.find("Transfer-Encoding:"), std::string::npos);
        if (code == 304) {
            EXPECT_LT(bytes.find("Content-Length: 7\r\n"), end);
        } else {
            EXPECT_EQ(bytes.find("Content-Length:"), std::string::npos);
        }
        EXPECT_EQ(bytes.size(), end);
        EXPECT_EQ(waitForClose(client), asio::error::eof);
    }
}

void verifyStalledDownstream(bool total_deadline) {
    ClosingUpstream upstream(ClosingUpstream::Mode::LargeBody);
    pulsegate::http::ProxyLimits limits;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    limits.response_parser.max_body_bytes = 8388608;
    if (total_deadline)
        limits.total_timeout = std::chrono::milliseconds(600);
    else
        limits.downstream_write_timeout = std::chrono::milliseconds(250);
    limits.health_thresholds.unhealthy_threshold = 1;
    ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
    asio::io_context io;
    tcp::socket client(io, tcp::v4());
    client.set_option(asio::socket_base::receive_buffer_size(1024));
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string bytes;
    asio::read_until(client, asio::dynamic_buffer(bytes), "\r\n\r\n");
    ASSERT_TRUE(bytes.starts_with("HTTP/1.1 200"));
    const auto log = gateway.firstLog();
    ASSERT_NE(log.find("\"outcome\":\"downstream_timeout\""), std::string::npos) << log;
    EXPECT_EQ(gateway.health().consecutive_failures, 0U);
    EXPECT_EQ(gateway.health().consecutive_successes, 0U);
    const auto metrics = gateway.metrics();
    EXPECT_NE(metrics.find("pulsegate_proxy_body_frame_bytes 0\n"), std::string::npos);
    const std::string key = "pulsegate_proxy_body_frame_peak_bytes ";
    const auto start = metrics.find("\n" + key);
    ASSERT_NE(start, std::string::npos);
    const auto peak = std::stoul(metrics.substr(start + 1 + key.size()));
    EXPECT_GT(peak, 0U);
    EXPECT_LE(peak, limits.read_chunk_bytes + 8);
    EXPECT_TRUE(exchange(gateway, {kPoolRequest}).starts_with("HTTP/1.1 200"));
    EXPECT_EQ(upstream.connections.load(), 2U);
}

TEST(AsyncHttpServerTest, StalledDownstreamTimesOutAndReleasesSingleLease) {
    verifyStalledDownstream(true);
}

TEST(AsyncHttpServerTest, WriteDeadlineCancelsStalledDownstreamBeforeTotalDeadline) {
    verifyStalledDownstream(false);
}

TEST(AsyncHttpServerTest, ForwardsEofBodyAndLargeChunkThroughTinyReadWindow) {
    for (const bool chunked : {true, false}) {
        std::string body(16384, 'z');
        const std::string wire =
            chunked ? "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4000\r\n" + body +
                          "\r\n0\r\n\r\n"
                    : "HTTP/1.0 200 OK\r\n\r\n" + body;
        MockUpstream fixture({wire}, 1, std::chrono::milliseconds(0), !chunked);
        pulsegate::http::ProxyLimits limits;
        limits.read_chunk_bytes = 256;
        limits.max_buffer_bytes = 512;
        ProxyRunningServer gateway(
            {{.host = "127.0.0.1", .service = std::to_string(fixture.endpoint().port())}},
            std::nullopt, limits);
        asio::io_context io;
        tcp::socket client(io);
        client.connect(gateway.endpoint());
        asio::write(client, asio::buffer(kPoolRequest));
        std::string response;
        boost::system::error_code error;
        asio::read(client, asio::dynamic_buffer(response), error);
        ASSERT_EQ(error, asio::error::eof);
        ASSERT_TRUE(response.starts_with("HTTP/1.1 200 OK"));
        auto offset = response.find("\r\n\r\n") + 4;
        std::string decoded;
        while (offset < response.size()) {
            const auto end = response.find("\r\n", offset);
            ASSERT_NE(end, std::string::npos);
            const auto length = std::stoul(response.substr(offset, end - offset), nullptr, 16);
            ASSERT_LE(length, limits.read_chunk_bytes);
            if (!length) break;
            decoded.append(response, end + 2, length);
            offset = end + 2 + length;
            ASSERT_EQ(response.substr(offset, 2), "\r\n");
            offset += 2;
        }
        EXPECT_EQ(response.substr(offset), "0\r\n\r\n");
        EXPECT_EQ(decoded, body);
    }
}

TEST(AsyncHttpServerTest, DefaultReadWindowPreservesPayloadFramingAndFrameBound) {
    std::string body(65536 + 17, '\0');
    for (std::size_t i = 0; i < body.size(); ++i) body[i] = static_cast<char>((i * 73 + 19) & 255);
    for (int kind = 0; kind < 3; ++kind) {
        const auto head =
            kind == 0
                ? "HTTP/1.1 200 OK\r\nContent-Length: " + std::to_string(body.size()) + "\r\n\r\n"
            : kind == 1
                ? std::string("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n10011\r\n")
                : std::string("HTTP/1.0 200 OK\r\n\r\n");
        MockUpstream fixture({head, body.substr(0, 8191), body.substr(8191, 8194),
                              body.substr(16385), kind == 1 ? "\r\n0\r\n\r\n" : ""},
                             1, std::chrono::milliseconds(0), kind == 2);
        pulsegate::http::ProxyLimits limits;
        limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
        ProxyRunningServer gateway(
            {{.host = "127.0.0.1", .service = std::to_string(fixture.endpoint().port())}},
            std::nullopt, limits);
        asio::io_context io;
        tcp::socket client(io);
        client.connect(gateway.endpoint());
        asio::write(client, asio::buffer(kPoolRequest));
        std::string response;
        boost::system::error_code error;
        asio::read(client, asio::dynamic_buffer(response), error);
        ASSERT_EQ(error, asio::error::eof);
        ASSERT_TRUE(response.starts_with("HTTP/1.1 200 OK"));
        const auto header_end = response.find("\r\n\r\n");
        ASSERT_NE(header_end, std::string::npos);
        if (kind == 0) {
            EXPECT_LT(response.find("Content-Length: " + std::to_string(body.size()) + "\r\n"),
                      header_end);
            EXPECT_EQ(response.find("Transfer-Encoding:"), std::string::npos);
            EXPECT_EQ(response.substr(header_end + 4), body);
        } else {
            ASSERT_LT(response.find("Transfer-Encoding: chunked\r\n"), header_end);
            std::string decoded;
            auto offset = header_end + 4;
            for (;;) {
                const auto end = response.find("\r\n", offset);
                ASSERT_NE(end, std::string::npos);
                std::size_t length = 0;
                const auto parsed =
                    std::from_chars(response.data() + offset, response.data() + end, length, 16);
                ASSERT_EQ(parsed.ec, std::errc{});
                ASSERT_EQ(parsed.ptr, response.data() + end);
                ASSERT_LE(length, limits.read_chunk_bytes);
                if (!length) break;
                ASSERT_LE(end + 2 + length + 2, response.size());
                decoded.append(response, end + 2, length);
                offset = end + 2 + length;
                ASSERT_EQ(response.substr(offset, 2), "\r\n");
                offset += 2;
            }
            EXPECT_EQ(response.substr(offset), "0\r\n\r\n");
            EXPECT_EQ(decoded, body);
        }
        ASSERT_TRUE(waitUntil([&] {
            return gateway.metrics().find("pulsegate_proxy_body_frame_bytes 0\n") !=
                   std::string::npos;
        }));
        const auto metrics = gateway.metrics();
        const std::string key = "\npulsegate_proxy_body_frame_peak_bytes ";
        const auto pos = metrics.find(key);
        ASSERT_NE(pos, std::string::npos);
        const auto peak = std::stoul(metrics.substr(pos + key.size()));
        EXPECT_GT(peak, 0U);
        EXPECT_LE(peak, limits.read_chunk_bytes + (kind == 0 ? 0 : 8));
    }
}

TEST(AsyncHttpServerTest, DefaultReadWindowResetAfterBodyDiscardsLeaseAndDrainsFrames) {
    ClosingUpstream upstream(ClosingUpstream::Mode::LargeBody);
    pulsegate::http::ProxyLimits limits;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    limits.response_parser.max_body_bytes = 8388608;
    ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
    asio::io_context io;
    tcp::socket client(io, tcp::v4());
    client.set_option(asio::socket_base::receive_buffer_size(1024));
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string response;
    const auto offset = asio::read_until(client, asio::dynamic_buffer(response), "\r\n\r\n");
    ASSERT_TRUE(response.starts_with("HTTP/1.1 200 OK"));
    EXPECT_LT(response.find("Content-Length: 8388608\r\n"), offset);
    EXPECT_EQ(response.find("Transfer-Encoding:"), std::string::npos);
    const auto required = offset + limits.read_chunk_bytes;
    if (response.size() < required)
        asio::read(client, asio::dynamic_buffer(response),
                   asio::transfer_exactly(required - response.size()));
    ASSERT_EQ(response.substr(offset, limits.read_chunk_bytes),
              std::string(limits.read_chunk_bytes, 'x'));
    client.set_option(asio::socket_base::linger(true, 0));
    client.close();
    const auto log = gateway.firstLog();
    ASSERT_NE(log.find("\"outcome\":\"downstream_cancelled\""), std::string::npos) << log;
    EXPECT_EQ(gateway.health().consecutive_failures, 0U);
    EXPECT_EQ(gateway.health().consecutive_successes, 0U);
    EXPECT_NE(gateway.metrics().find("pulsegate_proxy_body_frame_bytes 0\n"), std::string::npos);
    const auto next = exchange(gateway, {kPoolRequest});
    EXPECT_TRUE(next.starts_with("HTTP/1.1 200"));
    EXPECT_TRUE(next.ends_with("\r\n\r\nOK"));
    EXPECT_EQ(upstream.connections.load(), 2U);
}

TEST(AsyncHttpServerTest, Complete503PreservesStatusAndSeparatesCircuitPolicy) {
    for (bool count : {true, false}) {
        MockUpstream upstream({"HTTP/1.1 503 Unavailable\r\nContent-Length: 2\r\n\r\nNO"});
        pulsegate::http::ProxyLimits limits;
        limits.circuit_breaker.failure_threshold = 1;
        limits.count_5xx_as_health_failure = count;
        ProxyRunningServer gateway(
            {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}},
            std::nullopt, limits);
        gateway.startSecondWorker();
        const auto response = exchange(gateway, {kPoolRequest});
        EXPECT_TRUE(response.starts_with("HTTP/1.1 503 "));
        EXPECT_TRUE(response.ends_with("\r\n\r\nNO"));
        const auto log = gateway.firstLog();
        EXPECT_NE(log.find("\"status\":503"), std::string::npos) << log;
        EXPECT_NE(log.find("\"outcome\":\"complete\""), std::string::npos);
        const auto metrics = gateway.metrics();
        EXPECT_NE(metrics.find("route=\"proxy\",status_class=\"5xx\"} 1"), std::string::npos);
        EXPECT_TRUE(hasUpstreamSample(metrics, "result=\"success\""));
        EXPECT_TRUE(hasUpstreamSample(metrics, count ? "state=\"open\"" : "state=\"closed\""));
        EXPECT_EQ(upstream.connectionCount(), 1U);
        if (count) {
            EXPECT_TRUE(exchange(gateway, {kPoolRequest}).ends_with("upstream circuit is open\n"));
            EXPECT_TRUE(hasUpstreamSample(gateway.metrics(), "result=\"circuit_open\""));
        }
    }
}

TEST(AsyncHttpServerTest, StreamingFailuresKeepCommittedStatusAndCloseWithoutSecondResponse) {
    for (auto mode : {ClosingUpstream::Mode::Truncate, ClosingUpstream::Mode::BeforeTimeout,
                      ClosingUpstream::Mode::AfterTimeout}) {
        SCOPED_TRACE(static_cast<int>(mode));
        ClosingUpstream upstream(mode);
        pulsegate::http::ProxyLimits limits;
        limits.response_timeout = std::chrono::milliseconds(150);
        limits.health_thresholds.unhealthy_threshold = 1;
        ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
        gateway.startSecondWorker();
        const bool before = mode == ClosingUpstream::Mode::BeforeTimeout;
        if (before) {
            EXPECT_TRUE(exchange(gateway, {kPoolRequest}).starts_with("HTTP/1.1 504 "));
        } else {
            asio::io_context io;
            tcp::socket client(io);
            client.connect(gateway.endpoint());
            asio::write(client, asio::buffer(kPoolRequest));
            std::string head;
            const auto end = asio::read_until(client, asio::dynamic_buffer(head), "\r\n\r\n");
            ASSERT_TRUE(head.starts_with("HTTP/1.1 200 OK"));
            EXPECT_EQ(head.size(), end);
            if (mode == ClosingUpstream::Mode::Truncate) upstream.release();
            EXPECT_EQ(waitForClose(client), asio::error::eof);
        }
        const auto log = gateway.firstLog();
        EXPECT_NE(log.find(before ? "\"status\":504" : "\"status\":200"), std::string::npos);
        const std::string outcome =
            mode == ClosingUpstream::Mode::Truncate ? "truncated" : "timeout";
        EXPECT_NE(log.find("\"outcome\":\"" + outcome + "\""), std::string::npos) << log;
        const auto metrics = gateway.metrics();
        EXPECT_TRUE(hasUpstreamSample(metrics, "result=\"" + outcome + "\""));
        EXPECT_EQ(metrics.find("pulsegate_upstream_requests_total{result=\"success\""),
                  std::string::npos);
        EXPECT_NE(metrics.find(before ? "status_class=\"5xx\"" : "status_class=\"2xx\""),
                  std::string::npos);
        EXPECT_TRUE(exchange(gateway, {kPoolRequest}).ends_with("no healthy upstream\n"));
        EXPECT_TRUE(hasUpstreamSample(gateway.metrics(), "result=\"no_healthy_upstream\""));
        EXPECT_EQ(upstream.connections.load(), 1U);
    }
}

TEST(AsyncHttpServerTest, CancelledFinalChunkDoesNotRewardOrPenalizeUpstream) {
    MockUpstream upstream(
        {"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
         "\r\n2\r\nOK\r\n0\r\n\r\n"});
    pulsegate::http::ProxyLimits limits;
    limits.circuit_breaker.failure_threshold = 1;
    limits.health_thresholds.unhealthy_threshold = 1;
    ProxyRunningServer gateway(
        {{.host = "127.0.0.1", .service = std::to_string(upstream.endpoint().port())}},
        std::nullopt, limits, WriteFault::CancelFinalChunk);
    gateway.startSecondWorker();
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string bytes;
    asio::read_until(client, asio::dynamic_buffer(bytes), "\r\n\r\n2\r\nOK\r\n");
    EXPECT_EQ(waitForClose(client), asio::error::eof);
    const auto log = gateway.firstLog();
    EXPECT_NE(log.find("\"outcome\":\"downstream_cancelled\""), std::string::npos);
    EXPECT_NE(log.find("\"status\":200"), std::string::npos);
    const auto metrics = gateway.metrics();
    EXPECT_TRUE(hasUpstreamSample(metrics, "result=\"downstream_cancelled\""));
    EXPECT_TRUE(hasUpstreamSample(metrics, "state=\"closed\""));
    const auto health = gateway.health();
    EXPECT_EQ(health.consecutive_failures, 0U);
    EXPECT_EQ(health.consecutive_successes, 0U);
}

TEST(AsyncHttpServerTest, ClientResetDuringBodyLeavesHealthNeutral) {
    ClosingUpstream upstream(ClosingUpstream::Mode::HoldBody);
    pulsegate::http::ProxyLimits limits;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
    gateway.startSecondWorker();
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string head;
    asio::read_until(client, asio::dynamic_buffer(head), "\r\n\r\n");
    ASSERT_TRUE(head.starts_with("HTTP/1.1 200 OK"));
    client.set_option(asio::socket_base::linger(true, 0));
    client.close();
    upstream.release();
    const auto log = gateway.firstLog();
    EXPECT_NE(log.find("\"outcome\":\"downstream_cancelled\""), std::string::npos) << log;
    EXPECT_TRUE(hasUpstreamSample(gateway.metrics(), "result=\"downstream_cancelled\""));
    EXPECT_EQ(gateway.health().consecutive_failures, 0U);
    EXPECT_EQ(gateway.health().consecutive_successes, 0U);
    EXPECT_NE(gateway.metrics().find("pulsegate_proxy_body_frame_bytes 0\n"), std::string::npos);
    EXPECT_TRUE(exchange(gateway, {kPoolRequest}).starts_with("HTTP/1.1 200"));
    EXPECT_EQ(upstream.connections.load(), 2U);
}

TEST(AsyncHttpServerTest, ExceptionAfterHeaderNeverWritesSecondResponse) {
    ClosingUpstream upstream;
    ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, std::nullopt,
                               WriteFault::ThrowOnBody);
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    asio::write(client, asio::buffer(kPoolRequest));
    std::string head;
    const auto end = asio::read_until(client, asio::dynamic_buffer(head), "\r\n\r\n");
    ASSERT_TRUE(head.starts_with("HTTP/1.1 200 OK"));
    EXPECT_EQ(head.size(), end);
    EXPECT_EQ(waitForClose(client), asio::error::eof);
    const auto log = gateway.firstLog();
    EXPECT_NE(log.find("\"outcome\":\"local_error\""), std::string::npos) << log;
    EXPECT_NE(log.find("\"status\":200"), std::string::npos);
    EXPECT_EQ(gateway.health().consecutive_failures, 0U);
}

TEST(AsyncHttpServerTest, OpensFreshConnectionAfterEachExplicitClose) {
    ClosingUpstream upstream;
    ProxyRunningServer gateway({upstream.endpoint()});
    gateway.startSecondWorker();
    for (int i = 0; i < 4; ++i) {
        const auto response = exchange(gateway, {kPoolRequest});
        EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
        EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
    }
    EXPECT_EQ(upstream.connections.load(), 4U);
}

TEST(AsyncHttpServerTest, TruncatedResponseFreesSlotForQueuedRequest) {
    ClosingUpstream upstream(ClosingUpstream::Mode::Truncate);
    pulsegate::http::ProxyLimits limits;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    limits.pool_limits.max_waiters = 1;
    limits.pool_limits.acquire_timeout = std::chrono::seconds(3);
    ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
    gateway.startSecondWorker();
    asio::io_context context;
    tcp::socket first(context);
    first.connect(gateway.endpoint());
    asio::write(first, asio::buffer(kPoolRequest));
    std::string head;
    asio::read_until(first, asio::dynamic_buffer(head), "\r\n\r\n");
    ASSERT_TRUE(head.starts_with("HTTP/1.1 200 OK\r\n"));

    // A holds the only lease. Of two contenders, one must be queued before
    // the other can receive the queue-full rejection.
    auto send = [&] { return exchange(gateway, {kPoolRequest}); };
    auto left = std::async(std::launch::async, send);
    auto right = std::async(std::launch::async, send);
    auto ready = [](auto& f) {
        return f.wait_for(std::chrono::seconds(0)) == std::future_status::ready;
    };
    const bool rejected = waitUntil([&] { return ready(left) || ready(right); });
    if (ready(right)) std::swap(left, right);
    EXPECT_NE(gateway.metrics().find("pulsegate_upstream_pool_waiters 1\n"), std::string::npos);
    upstream.release();
    ASSERT_TRUE(rejected);
    EXPECT_TRUE(left.get().starts_with("HTTP/1.1 503 "));
    EXPECT_EQ(waitForClose(first), asio::error::eof);
    const auto response = right.get();
    EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
    EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
    EXPECT_EQ(upstream.connections.load(), 2U);
    const auto metrics = gateway.metrics();
    EXPECT_NE(metrics.find("pulsegate_upstream_pool_waiters 0\n"), std::string::npos);
    EXPECT_NE(metrics.find("pulsegate_upstream_pool_wait_duration_seconds_count 1\n"),
              std::string::npos);
}

TEST(AsyncHttpServerTest, PoolTimeoutBalancesWaitersWithoutCountingAnotherConnect) {
    ClosingUpstream upstream(ClosingUpstream::Mode::Truncate);
    pulsegate::http::ProxyLimits limits;
    limits.pool_limits.max_connections = limits.pool_limits.max_idle_connections = 1;
    limits.pool_limits.acquire_timeout = std::chrono::milliseconds(100);
    ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
    asio::io_context context;
    tcp::socket first(context);
    first.connect(gateway.endpoint());
    asio::write(first, asio::buffer(kPoolRequest));
    std::string head;
    asio::read_until(first, asio::dynamic_buffer(head), "\r\n\r\n");
    const auto response = exchange(gateway, {kPoolRequest});
    const auto metrics = gateway.metrics();
    upstream.release();
    EXPECT_TRUE(response.starts_with("HTTP/1.1 503 "));
    EXPECT_NE(metrics.find("pulsegate_upstream_pool_waiters 0\n"), std::string::npos);
    EXPECT_NE(metrics.find("pulsegate_upstream_pool_wait_duration_seconds_count 1\n"),
              std::string::npos);
    EXPECT_NE(metrics.find("pulsegate_upstream_connect_duration_seconds_count{"),
              std::string::npos);
    EXPECT_EQ(upstream.connections.load(), 1U);
}

// Fill three independent leased connections before answering. They stay idle
// until the test observes all three completed proxy transactions, then the
// peer closes or sends an unexpected idle byte. No production timeout is
// shortened and no arbitrary sleep is used to establish the idle boundary.
class IdleRetiringUpstream {
   public:
    enum class Mode { Fin, Reset, UnexpectedByte };
    static constexpr std::size_t count = 3;
    explicit IdleRetiringUpstream(Mode mode) : retired_(retired_promise_.get_future()) {
        asio::co_spawn(context_, serve(mode), asio::detached);
        worker_ = std::jthread([this] { context_.run(); });
    }
    ~IdleRetiringUpstream() {
        context_.stop();
        worker_.join();
    }
    pulsegate::http::UpstreamEndpoint endpoint() const {
        return {.host = "127.0.0.1", .service = std::to_string(port_)};
    }
    bool retire() {
        asio::post(context_, [this] { gate_.expires_at(std::chrono::steady_clock::now()); });
        return retired_.wait_for(std::chrono::seconds(2)) == std::future_status::ready &&
               retired_.get();
    }
    std::atomic_size_t accepted{0};
    std::atomic_size_t posts{0};
    std::atomic_size_t retired_request_bytes{0};
    std::atomic_bool finished{false};

   private:
    asio::awaitable<void> serve(Mode mode) {
        std::vector<tcp::socket> idle;
        for (std::size_t i = 0; i < count; ++i) {
            auto socket = co_await acceptor_.async_accept(asio::use_awaitable);
            ++accepted;
            std::string request;
            co_await asio::async_read_until(socket, asio::dynamic_buffer(request), "\r\n\r\n",
                                            asio::use_awaitable);
            EXPECT_TRUE(request.starts_with("GET /proxy/item "));
            idle.push_back(std::move(socket));
        }
        const std::string_view keep =
            "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nOK";
        for (auto& socket : idle)
            co_await asio::async_write(socket, asio::buffer(keep), asio::use_awaitable);
        boost::system::error_code ignored;
        co_await gate_.async_wait(asio::redirect_error(asio::use_awaitable, ignored));
        for (auto& socket : idle) {
            if (mode == Mode::Fin) {
                socket.shutdown(tcp::socket::shutdown_send);
            } else if (mode == Mode::Reset) {
                socket.set_option(asio::socket_base::linger(true, 0));
                socket.close();
            } else {
                co_await asio::async_write(socket, asio::buffer("!", 1), asio::use_awaitable);
            }
        }
        if (mode != Mode::Reset) {
            // Observe the actual Linux TCP acknowledgement, rather than
            // assuming a scheduled FIN or data byte has arrived at the peer.
            asio::steady_timer poll(context_);
            const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
            for (;;) {
                bool ready = true;
                for (auto& socket : idle) {
                    tcp_info info{};
                    socklen_t len = sizeof(info);
                    if (::getsockopt(socket.native_handle(), IPPROTO_TCP, TCP_INFO, &info, &len) ||
                        (mode == Mode::Fin ? info.tcpi_state != TCP_FIN_WAIT2
                                           : info.tcpi_unacked != 0)) {
                        ready = false;
                        break;
                    }
                }
                if (ready) break;
                if (std::chrono::steady_clock::now() >= deadline) {
                    retired_promise_.set_value(false);
                    co_return;
                }
                poll.expires_after(std::chrono::milliseconds(1));
                co_await poll.async_wait(asio::use_awaitable);
            }
        }
        retired_promise_.set_value(true);
        for (std::size_t i = 0; i < count; ++i) {
            auto socket = co_await acceptor_.async_accept(asio::use_awaitable);
            ++accepted;
            std::string request;
            const auto header = co_await asio::async_read_until(
                socket, asio::dynamic_buffer(request), "\r\n\r\n", asio::use_awaitable);
            EXPECT_TRUE(request.starts_with("POST /proxy/item "));
            if (request.size() == header)
                co_await asio::async_read(socket, asio::dynamic_buffer(request),
                                          asio::transfer_exactly(1), asio::use_awaitable);
            EXPECT_EQ(request.substr(header), "x");
            ++posts;
            const std::string_view response =
                "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK";
            co_await asio::async_write(socket, asio::buffer(response), asio::use_awaitable);
        }
        // The retired peers retained in this fixture must not have received
        // even a prefix of the subsequently submitted non-idempotent requests.
        for (auto& socket : idle) {
            if (!socket.is_open()) continue;
            char peek;
            const auto received = ::recv(socket.native_handle(), &peek, 1, MSG_PEEK | MSG_DONTWAIT);
            if (received > 0) ++retired_request_bytes;
        }
        finished.store(true, std::memory_order_release);
    }

    asio::io_context context_;
    tcp::acceptor acceptor_{context_, tcp::endpoint(asio::ip::make_address("127.0.0.1"), 0)};
    const unsigned short port_ = acceptor_.local_endpoint().port();
    asio::steady_timer gate_{context_, std::chrono::steady_clock::time_point::max()};
    std::promise<bool> retired_promise_;
    std::future<bool> retired_;
    std::jthread worker_;
};

TEST(AsyncHttpServerTest, RetiresStaleIdleSocketsBeforeSubmittingPost) {
    for (const auto mode : {IdleRetiringUpstream::Mode::Fin, IdleRetiringUpstream::Mode::Reset,
                            IdleRetiringUpstream::Mode::UnexpectedByte}) {
        IdleRetiringUpstream upstream(mode);
        pulsegate::http::ProxyLimits limits;
        limits.pool_limits.max_connections = IdleRetiringUpstream::count;
        limits.pool_limits.max_idle_connections = IdleRetiringUpstream::count;
        limits.circuit_breaker.failure_threshold = 1;
        ProxyRunningServer gateway({upstream.endpoint()}, std::nullopt, limits);
        gateway.startSecondWorker();
        asio::io_context context;
        std::vector<tcp::socket> warm;
        for (std::size_t i = 0; i < IdleRetiringUpstream::count; ++i) {
            warm.emplace_back(context);
            warm.back().connect(gateway.endpoint());
            asio::write(warm.back(), asio::buffer(kPoolRequest));
        }
        for (auto& socket : warm) {
            ResponseReader reader(socket);
            const auto response = reader.readResponse();
            EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
            EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
        }
        ASSERT_TRUE(waitUntil([&] {
            return gateway.metrics().find("pulsegate_proxy_duration_seconds_count 3\n") !=
                   std::string::npos;
        }));
        ASSERT_EQ(upstream.accepted.load(), 3U);
        ASSERT_TRUE(upstream.retire());
        for (std::size_t i = 0; i < IdleRetiringUpstream::count; ++i) {
            const auto response = exchange(
                gateway, {"POST /proxy/item HTTP/1.1\r\nHost: demo\r\nContent-Length: 1\r\n"
                          "Connection: close\r\n\r\nx"});
            EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
            EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
        }
        ASSERT_TRUE(waitUntil([&] {
            return gateway.metrics().find("pulsegate_proxy_duration_seconds_count 6\n") !=
                   std::string::npos;
        }));
        EXPECT_EQ(upstream.accepted.load(), 6U);
        EXPECT_EQ(upstream.posts.load(), 3U);
        ASSERT_TRUE(waitUntil([&] { return upstream.finished.load(std::memory_order_acquire); }));
        EXPECT_EQ(upstream.retired_request_bytes.load(), 0U);
        EXPECT_EQ(gateway.health().consecutive_failures, 0U);
        const auto metrics = gateway.metrics();
        EXPECT_TRUE(hasUpstreamSample(metrics, "state=\"closed\"", upstream.endpoint().service));
        EXPECT_EQ(metrics.find("result=\"truncated\""), std::string::npos);
        EXPECT_EQ(metrics.find("result=\"connect_failure\""), std::string::npos);
        const auto connect = metrics.find("pulsegate_upstream_connect_duration_seconds_count{");
        ASSERT_NE(connect, std::string::npos);
        EXPECT_TRUE(
            metrics.substr(connect, metrics.find('\n', connect) - connect).ends_with("} 6"));
        EXPECT_EQ(metrics.find("result=\"circuit_open\""), std::string::npos);
    }
}

TEST(AsyncHttpServerTest, ReusesAnEligibleUpstreamConnectionAcrossTransactions) {
    MockUpstream upstream(
        {"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nOK"}, 4);
    const auto endpoint = upstream.endpoint();
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}});

    gateway.startSecondWorker();
    for (int i = 0; i < 4; ++i) {
        const auto response = exchange(gateway, {kPoolRequest});
        EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
        EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
    }
    EXPECT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
    EXPECT_EQ(upstream.connectionCount(), 1U);
    EXPECT_TRUE(waitUntil([&] {
        return gateway.metrics().find("pulsegate_proxy_duration_seconds_count 4\n") !=
               std::string::npos;
    }));
    const auto metrics = gateway.metrics();
    const auto start = metrics.find("pulsegate_upstream_connect_duration_seconds_count{");
    ASSERT_NE(start, std::string::npos);
    EXPECT_TRUE(metrics.substr(start, metrics.find('\n', start) - start).ends_with("} 1"));
    EXPECT_NE(metrics.find("pulsegate_upstream_pool_wait_duration_seconds_count 0\n"),
              std::string::npos);
}

TEST(AsyncHttpServerTest, LateCancellationOfCompletedSessionCannotCloseReusedTransport) {
    using namespace pulsegate::http;
    MockUpstream upstream(
        {"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nOK"}, 2);
    const auto endpoint = upstream.endpoint();
    asio::io_context context;
    const auto first_owner = asio::make_strand(context);
    const auto second_owner = asio::make_strand(context);
    ProxyLimits limits;
    limits.total_timeout = std::chrono::seconds(2);
    limits.pool_limits.max_connections = 1;
    limits.pool_limits.max_idle_connections = 1;
    ReverseProxy proxy(
        context.get_executor(),
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}},
        limits);
    std::shared_ptr<ProxySession> completed;
    std::string first_frames;
    std::string second_frames;
    RequestContext first{};
    first.executor = first_owner;
    first.set_current_proxy = [&](std::weak_ptr<ProxySession> next) {
        EXPECT_TRUE(first_owner.running_in_this_thread());
        if (auto session = next.lock()) completed = std::move(session);
    };
    first.write_downstream = [&](std::string bytes) -> pulsegate::net::Awaitable<bool> {
        EXPECT_TRUE(first_owner.running_in_this_thread());
        first_frames += bytes;
        co_return true;
    };
    RequestContext second{};
    second.executor = second_owner;
    second.write_downstream = [&](std::string bytes) -> pulsegate::net::Awaitable<bool> {
        EXPECT_TRUE(second_owner.running_in_this_thread());
        second_frames += bytes;
        co_return true;
    };
    HttpRequest request;
    request.method = HttpMethod::Get;
    request.target = "/proxy/";
    request.headers.add("Host", "localhost");
    auto guard = asio::make_work_guard(context);
    std::jthread worker1([&] { context.run(); });
    std::jthread worker2([&] { context.run(); });
    auto first_result = asio::co_spawn(first_owner, proxy(first, request), asio::use_future);
    const auto first_ready = first_result.wait_for(std::chrono::seconds(3));
    EXPECT_EQ(first_ready, std::future_status::ready);
    if (first_ready == std::future_status::ready) {
        EXPECT_NO_THROW(EXPECT_TRUE(first_result.get().already_written));
        EXPECT_TRUE(first_frames.ends_with("\r\n\r\nOK"));
        EXPECT_TRUE(completed);
        if (completed) {
            // Keep the old transaction alive even after its lease was
            // returned. Execute a late cancel before the next transaction.
            auto cancelled = std::make_shared<std::promise<void>>();
            auto cancel_done = cancelled->get_future();
            asio::post(first_owner, [completed, cancelled] {
                completed->cancel(ProxyStopReason::DownstreamClosed);
                cancelled->set_value();
            });
            EXPECT_EQ(cancel_done.wait_for(std::chrono::seconds(2)), std::future_status::ready);
            auto second_result =
                asio::co_spawn(second_owner, proxy(second, request), asio::use_future);
            const auto second_ready = second_result.wait_for(std::chrono::seconds(3));
            EXPECT_EQ(second_ready, std::future_status::ready);
            if (second_ready == std::future_status::ready) {
                EXPECT_NO_THROW(EXPECT_TRUE(second_result.get().already_written));
                EXPECT_TRUE(second_frames.ends_with("\r\n\r\nOK"));
            }
        }
    }
    proxy.stop();
    guard.reset();
    worker1.join();
    worker2.join();
    EXPECT_TRUE(waitUntil([&] { return upstream.received(); }));
    EXPECT_EQ(upstream.connectionCount(), 1U);
}

TEST(AsyncHttpServerTest, RateLimitRejectsBeforeASecondProxyRequestReachesUpstream) {
    MockUpstream upstream({"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK"});
    const auto endpoint = upstream.endpoint();
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}},
        pulsegate::http::RateLimitConfig{.requests_per_second = 1.0,
                                         .burst = 1.0,
                                         .per_client = true,
                                         .shard_count = 2,
                                         .max_keys = 8,
                                         .idle_ttl = std::chrono::seconds(1)});

    const auto first =
        exchange(gateway, {"GET /proxy/first HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n"});
    const auto rejected = exchange(
        gateway, {"GET /proxy/second HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n"});

    EXPECT_TRUE(first.ends_with("\r\n\r\nOK"));
    EXPECT_NE(rejected.find("HTTP/1.1 429 Too Many Requests\r\n"), std::string::npos);
    EXPECT_NE(rejected.find("retry-after: 1\r\n"), std::string::npos);
    EXPECT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
    EXPECT_EQ(upstream.request().find("GET /proxy/second"), std::string::npos);
    const auto metrics = gateway.metrics();
    EXPECT_NE(metrics.find(
                  "pulsegate_rate_limit_requests_total{outcome=\"allowed\",scope=\"route\"} 1\n"),
              std::string::npos);
    EXPECT_NE(metrics.find(
                  "pulsegate_rate_limit_requests_total{outcome=\"rejected\",scope=\"route\"} 1\n"),
              std::string::npos);
}

TEST(AsyncHttpServerTest, IdenticalGetsReachUpstreamWithoutCacheHeaders) {
    ClosingUpstream upstream;
    ProxyRunningServer gateway({upstream.endpoint()});
    for (int i = 0; i < 2; ++i) {
        const auto response = exchange(gateway, {kPoolRequest});
        EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
        EXPECT_TRUE(response.ends_with("\r\n\r\nOK"));
        EXPECT_EQ(response.find("x-cache:"), std::string::npos);
    }
    EXPECT_EQ(upstream.connections.load(), 2U);
    EXPECT_EQ(gateway.metrics().find("pulsegate_cache_"), std::string::npos);
    EXPECT_EQ(gateway.metrics().find("pulsegate_response_cache_"), std::string::npos);
}

TEST(AsyncHttpServerTest, HeadReachesUpstreamWithoutForwardingCacheHeaderOrBody) {
    MockUpstream upstream(
        {"HTTP/1.1 200 OK\r\nContent-Length: 7\r\nX-Cache: HIT\r\n"
         "Connection: close\r\n\r\n"});
    const auto endpoint = upstream.endpoint();
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}});
    asio::io_context io;
    tcp::socket client(io);
    client.connect(gateway.endpoint());
    const std::string_view request =
        "HEAD /proxy/item HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n";
    asio::write(client, asio::buffer(request));
    std::string response;
    const auto end = asio::read_until(client, asio::dynamic_buffer(response), "\r\n\r\n");
    EXPECT_TRUE(response.starts_with("HTTP/1.1 200 OK\r\n"));
    EXPECT_NE(response.find("Content-Length: 7\r\n"), std::string::npos);
    EXPECT_EQ(response.find("Transfer-Encoding:"), std::string::npos);
    EXPECT_EQ(response.size(), end);
    EXPECT_EQ(waitForClose(client), asio::error::eof);
    EXPECT_EQ(response.find("x-cache:"), std::string::npos);
    ASSERT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
    EXPECT_TRUE(upstream.request().starts_with("HEAD /proxy/item "));
}

TEST(AsyncHttpServerTest, CircuitOpenRejectsBeforeAFourthFailureReachesUpstream) {
    MockUpstream upstream({"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 4\r\n"
                           "Connection: keep-alive\r\n\r\nfail"},
                          3);
    const auto endpoint = upstream.endpoint();
    pulsegate::http::ProxyLimits limits;
    limits.health_thresholds = {.healthy_threshold = 1, .unhealthy_threshold = 4};
    limits.circuit_breaker = {
        .failure_threshold = 3, .cooldown = std::chrono::seconds(5), .half_open_max_probes = 1};
    limits.pool_limits.max_connections = 1;
    limits.pool_limits.max_idle_connections = 1;
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}},
        std::nullopt, limits);

    for (const auto path : {"/proxy/one", "/proxy/two", "/proxy/three"}) {
        const auto response = exchange(gateway, {std::string("GET ") + path +
                                                 " HTTP/1.1\r\nHost: demo\r\n"
                                                 "Connection: close\r\n\r\n"});
        EXPECT_NE(response.find("HTTP/1.1 500 Internal Server Error\r\n"), std::string::npos);
    }
    const auto rejected =
        exchange(gateway, {"GET /proxy/four HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n"});

    EXPECT_NE(rejected.find("HTTP/1.1 503 Service Unavailable\r\n"), std::string::npos);
    EXPECT_NE(rejected.find("retry-after: 5\r\n"), std::string::npos);
    EXPECT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
    EXPECT_EQ(upstream.request().find("GET /proxy/four"), std::string::npos);
}

TEST(AsyncHttpServerTest, ConfiguredFiveHundredsDoNotTripCircuitWhenExcludedFromFailures) {
    MockUpstream upstream({"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 4\r\n"
                           "Connection: keep-alive\r\n\r\nfail"},
                          4);
    const auto endpoint = upstream.endpoint();
    pulsegate::http::ProxyLimits limits;
    limits.count_5xx_as_health_failure = false;
    limits.health_thresholds = {.healthy_threshold = 1, .unhealthy_threshold = 1};
    limits.circuit_breaker = {
        .failure_threshold = 1, .cooldown = std::chrono::seconds(5), .half_open_max_probes = 1};
    limits.pool_limits.max_connections = 1;
    limits.pool_limits.max_idle_connections = 1;
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}},
        std::nullopt, limits);

    for (const auto path : {"/proxy/one", "/proxy/two", "/proxy/three", "/proxy/four"}) {
        const auto response = exchange(gateway, {std::string("GET ") + path +
                                                 " HTTP/1.1\r\nHost: demo\r\n"
                                                 "Connection: close\r\n\r\n"});
        EXPECT_NE(response.find("HTTP/1.1 500 Internal Server Error\r\n"), std::string::npos);
    }
    EXPECT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
}

TEST(AsyncHttpServerTest, InFlightLimitRejectsBeforeSecondRequestReachesUpstreamPool) {
    MockUpstream upstream({"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK"},
                          1, std::chrono::milliseconds(100));
    const auto endpoint = upstream.endpoint();
    pulsegate::http::ProxyLimits limits;
    limits.max_in_flight_requests = 1;
    limits.pool_limits.max_connections = 1;
    limits.pool_limits.max_idle_connections = 1;
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}},
        std::nullopt, limits);

    std::string first_response;
    std::jthread first([&] {
        first_response = exchange(
            gateway, {"GET /proxy/first HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n"});
    });
    ASSERT_TRUE(waitUntil([&upstream] { return upstream.requestStarted(); }));
    const auto rejected = exchange(
        gateway, {"GET /proxy/second HTTP/1.1\r\nHost: demo\r\nConnection: close\r\n\r\n"});
    first.join();

    EXPECT_NE(first_response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    EXPECT_NE(rejected.find("HTTP/1.1 503 Service Unavailable\r\n"), std::string::npos);
    EXPECT_NE(rejected.find("retry-after: 1\r\n"), std::string::npos);
    EXPECT_TRUE(hasUpstreamSample(gateway.metrics(), "result=\"overloaded\""));
    EXPECT_EQ(upstream.request().find("GET /proxy/second"), std::string::npos);
    const auto metrics = gateway.metrics();
    EXPECT_NE(metrics.find(
                  "pulsegate_rate_limit_requests_total{outcome=\"allowed\",scope=\"route\"} 0\n"),
              std::string::npos);
    EXPECT_NE(metrics.find(
                  "pulsegate_rate_limit_requests_total{outcome=\"rejected\",scope=\"route\"} 0\n"),
              std::string::npos);
}

TEST(AsyncHttpServerTest, ServesTheSameProtocolWithOneTwoAndFourWorkers) {
    for (const auto thread_count : {1U, 2U, 4U}) {
        MultiThreadedRunningServer server(thread_count);
        const auto response = exchange(server, {kHealthRequest});
        EXPECT_NE(response.find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    }
}

TEST(AsyncHttpServerTest, SerializesHandlersForOnePipelinedSession) {
    std::atomic_int active{0};
    std::atomic_int maximum{0};
    MultiThreadedRunningServer server(4, [&active, &maximum](const pulsegate::http::HttpRequest&) {
        const auto now = active.fetch_add(1, std::memory_order_relaxed) + 1;
        updateMaximum(maximum, now);
        // Test-only contention probe; production handlers must not block an io worker.
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
        active.fetch_sub(1, std::memory_order_relaxed);
        pulsegate::http::HttpResponse response;
        response.body = "ok\n";
        return response;
    });

    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    constexpr std::string_view requests =
        "GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n"
        "GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n"
        "GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n"
        "GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n";
    asio::write(client, asio::buffer(requests));

    ResponseReader reader(client);
    for (int index = 0; index < 4; ++index) {
        EXPECT_NE(reader.readResponse().find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    }
    EXPECT_EQ(maximum.load(std::memory_order_relaxed), 1);
}

TEST(AsyncHttpServerTest, AllowsDifferentSessionsToAdvanceOnDifferentWorkers) {
    constexpr std::size_t kClients = 8;
    std::atomic_int active{0};
    std::atomic_int maximum{0};
    MultiThreadedRunningServer server(4, [&active, &maximum](const pulsegate::http::HttpRequest&) {
        const auto now = active.fetch_add(1, std::memory_order_relaxed) + 1;
        updateMaximum(maximum, now);
        // Test-only probe: separate Session strands may run concurrently.
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        active.fetch_sub(1, std::memory_order_relaxed);
        pulsegate::http::HttpResponse response;
        response.body = "ok\n";
        return response;
    });

    asio::io_context client_context;
    std::vector<tcp::socket> clients;
    clients.reserve(kClients);
    for (std::size_t index = 0; index < kClients; ++index) {
        clients.emplace_back(client_context);
        clients.back().connect(server.endpoint());
        asio::write(clients.back(), asio::buffer(kHealthRequest));
    }
    for (auto& client : clients) {
        ResponseReader reader(client);
        EXPECT_NE(reader.readResponse().find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    }
    EXPECT_GE(maximum.load(std::memory_order_relaxed), 2);
}

TEST(AsyncHttpServerTest, AcceptsExternalThreadStopOnMultiWorkerRuntime) {
    MultiThreadedRunningServer server(4, {}, shortTimeoutLimits());
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer("GET /healthz HTTP/1.1\r\nHo"));
    ASSERT_TRUE(waitUntil([&server] { return server.connectionCount() == 1U; }));

    std::jthread stop_thread([&server] { server.stop(); });
    stop_thread.join();
    EXPECT_TRUE(waitForClose(client));
    EXPECT_TRUE(
        waitUntil([&server] { return server.closedCount(StopReason::ServerShutdown) == 1U; }));
    EXPECT_EQ(server.connectionCount(), 0U);
}

TEST(AsyncHttpServerTest, DrainStopsAcceptingAndCompletesWhenNoSessionsRemain) {
    RunningServer server;
    const auto endpoint = server.endpoint();
    std::promise<bool> completed;
    server.beginDrain(std::chrono::milliseconds(100),
                      [&completed](bool drained) { completed.set_value(drained); });

    EXPECT_TRUE(completed.get_future().get());
    EXPECT_TRUE(server.isDraining());
    asio::io_context client_context;
    tcp::socket client(client_context);
    boost::system::error_code error;
    client.connect(endpoint, error);
    EXPECT_TRUE(error);
}

TEST(AsyncHttpServerTest, DrainClosesIncompleteSessionBeforeDeadline) {
    RunningServer server;
    asio::io_context client_context;
    tcp::socket client(client_context);
    client.connect(server.endpoint());
    asio::write(client, asio::buffer("GET /healthz HTTP/1.1\r\nHo"));
    ASSERT_TRUE(waitUntil([&server] { return server.connectionCount() == 1U; }));

    std::promise<bool> completed;
    server.beginDrain(std::chrono::milliseconds(20),
                      [&completed](bool drained) { completed.set_value(drained); });
    EXPECT_TRUE(completed.get_future().get());
    EXPECT_TRUE(waitForClose(client));
    EXPECT_TRUE(
        waitUntil([&server] { return server.closedCount(StopReason::ServerShutdown) == 1U; }));
}

TEST(AsyncHttpServerTest, DrainLetsSlowProxyRequestFinishBeforeDeadline) {
    MockUpstream upstream({"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nok\n"}, 1,
                          std::chrono::milliseconds(30));
    const auto endpoint = upstream.endpoint();
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}});

    std::promise<std::string> response;
    std::jthread request([&] {
        try {
            response.set_value(exchange(gateway, {"GET /proxy/slow HTTP/1.1\r\nHost: localhost\r\n"
                                                  "Connection: close\r\n\r\n"}));
        } catch (...) {
            response.set_exception(std::current_exception());
        }
    });
    ASSERT_TRUE(waitUntil([&upstream] { return upstream.requestStarted(); }));

    std::promise<bool> completed;
    gateway.beginDrain(std::chrono::milliseconds(250),
                       [&completed](bool drained) { completed.set_value(drained); });
    EXPECT_TRUE(completed.get_future().get());
    EXPECT_NE(response.get_future().get().find("HTTP/1.1 200 OK\r\n"), std::string::npos);
}

TEST(AsyncHttpServerTest, DrainForceClosesSlowProxyRequestAfterDeadline) {
    MockUpstream upstream({"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nok\n"}, 1,
                          std::chrono::milliseconds(500));
    const auto endpoint = upstream.endpoint();
    ProxyRunningServer gateway(
        {{.host = endpoint.address().to_string(), .service = std::to_string(endpoint.port())}});

    std::promise<void> request_finished;
    std::jthread request([&] {
        try {
            static_cast<void>(exchange(gateway, {"GET /proxy/slow HTTP/1.1\r\nHost: localhost\r\n"
                                                 "Connection: close\r\n\r\n"}));
        } catch (...) {
        }
        request_finished.set_value();
    });
    ASSERT_TRUE(waitUntil([&upstream] { return upstream.requestStarted(); }));

    std::promise<bool> completed;
    gateway.beginDrain(std::chrono::milliseconds(30),
                       [&completed](bool drained) { completed.set_value(drained); });
    EXPECT_FALSE(completed.get_future().get());
    EXPECT_EQ(request_finished.get_future().wait_for(std::chrono::milliseconds(200)),
              std::future_status::ready);
    EXPECT_TRUE(waitUntil([&upstream] { return upstream.received(); }));
}

TEST(AsyncHttpServerTest, DrainsRegistryAfterManyMultiWorkerConnections) {
    constexpr std::size_t kConnectionCount = 300;
    MultiThreadedRunningServer server(4);
    asio::io_context client_context;
    std::vector<tcp::socket> clients;
    clients.reserve(kConnectionCount);

    for (std::size_t index = 0; index < kConnectionCount; ++index) {
        clients.emplace_back(client_context);
        clients.back().connect(server.endpoint());
        asio::write(clients.back(), asio::buffer(kHealthRequest));
    }
    for (auto& client : clients) {
        ResponseReader reader(client);
        EXPECT_NE(reader.readResponse().find("HTTP/1.1 200 OK\r\n"), std::string::npos);
    }
    EXPECT_TRUE(waitUntil([&server] { return server.connectionCount() == 0U; }));
}

}  // namespace
