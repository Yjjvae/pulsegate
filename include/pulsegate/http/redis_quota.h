#pragma once

#include <atomic>
#include <memory>

#include "pulsegate/http/config.h"
#include "pulsegate/http/observability.h"
#include "pulsegate/net/asio_types.h"

namespace pulsegate::http {
class RedisQuota {
   public:
    RedisQuota(RedisConfig config, std::shared_ptr<Observability> metrics);
    net::Awaitable<RateLimitDecision> check(std::string id, SharedRateLimitConfig limit);

   private:
    RedisConfig config_;
    std::shared_ptr<Observability> observability_;
    std::atomic_size_t pending_{};
};
}  // namespace pulsegate::http
