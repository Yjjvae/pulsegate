#include "pulsegate/http/redis_quota.h"

#include <boost/asio/connect.hpp>
#include <boost/asio/read_until.hpp>
#include <boost/asio/write.hpp>
#include <charconv>
#include <stdexcept>
#include <utility>

#include "pulsegate/net/resolve_operation.h"
#include "pulsegate/runtime/scope_exit.h"

namespace pulsegate::http {
namespace {
// One clock for all gateways. Never refill twice across a backwards clock step.
// Expire only once an idle bucket would have completely refilled.
constexpr std::string_view script = R"lua(
local rate, burst = tonumber(ARGV[1]), tonumber(ARGV[2])
local t = redis.call('TIME')
local wall = t[1]*1000000 + t[2]
local state = redis.call('HMGET', KEYS[1], 'tokens', 'last')
local last = tonumber(state[2]) or wall
local now = math.max(last, wall)
local tokens = math.min(burst, (tonumber(state[1]) or burst) + (now-last)*rate/1000000)
local retry = 0
if tokens >= 1 then
    tokens = tokens - 1
else
    retry = math.ceil((1-tokens)*1000/rate + (now-wall)/1000)
end
redis.call('HSET', KEYS[1], 'tokens', string.format('%.17g', tokens), 'last', string.format('%.0f', now))
redis.call('PEXPIRE', KEYS[1], math.ceil(burst*1000/rate + (now-wall)/1000) + 1)
return retry
)lua";

std::string decimal(double value) {
    char buf[64];
    const auto result = std::to_chars(buf, buf + sizeof(buf), value);
    if (result.ec != std::errc{}) throw std::runtime_error("invalid quota");
    return {buf, result.ptr};
}

std::string command(const std::string& key, const SharedRateLimitConfig& limit) {
    std::string request = "*6\r\n";
    const auto append = [&](std::string_view part) {
        request += '$';
        request += std::to_string(part.size());
        request += "\r\n";
        request += part;
        request += "\r\n";
    };
    append("EVAL");
    append(script);
    append("1");
    append(key);
    append(decimal(limit.requests_per_second));
    append(decimal(limit.burst));
    return request;
}
}  // namespace

RedisQuota::RedisQuota(RedisConfig config, std::shared_ptr<Observability> metrics)
    : config_(std::move(config)), observability_(std::move(metrics)) {}

net::Awaitable<RateLimitDecision> RedisQuota::check(std::string id, SharedRateLimitConfig limit) {
    if (pending_.fetch_add(1) >= config_.max_pending) {
        pending_.fetch_sub(1);
        throw SharedQuotaBusy{};
    }
    const auto start = RateLimitClock::now();
    observability_->metrics().sharedStarted();
    const auto release = runtime::makeScopeExit([&] {
        pending_.fetch_sub(1);
        observability_->metrics().sharedFinished(RateLimitClock::now() - start);
    });

    const auto ex = co_await net::asio::this_coro::executor;
    auto lookup = std::make_shared<net::ResolveOperation>(ex);
    net::ErrorCode ec;
    const auto service = std::to_string(config_.port);
    auto endpoints = co_await lookup->resolve(config_.host, service, ec);
    if (ec) throw boost::system::system_error(ec);
    // Each connection carries exactly one EVAL. A lost reply can mean a committed
    // debit. Discard the socket even on timeout and never resubmit the command.
    net::tcp::socket socket(ex);
    co_await net::asio::async_connect(socket, endpoints, net::use_awaitable);
    const auto request = command(config_.key_prefix + id, limit);
    co_await net::asio::async_write(socket, net::asio::buffer(request), net::use_awaitable);
    std::string reply;
    const auto size = co_await net::asio::async_read_until(
        socket, net::asio::dynamic_buffer(reply, 128), "\r\n", net::use_awaitable);
    if (size < 4 || reply.front() != ':') throw std::runtime_error("expected Redis integer");
    const auto* end = reply.data() + size - 2;
    std::int64_t ms{};
    const auto parsed = std::from_chars(reply.data() + 1, end, ms);
    if (parsed.ec != std::errc{} || parsed.ptr != end || ms < 0 || ms > 31536000000LL)
        throw std::runtime_error("invalid Redis retry interval");
    co_return RateLimitDecision{.allowed = ms == 0, .retry_after = std::chrono::milliseconds(ms)};
}
}  // namespace pulsegate::http
