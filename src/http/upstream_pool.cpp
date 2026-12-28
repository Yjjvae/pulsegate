#include "pulsegate/http/upstream_pool.h"

#include <stdexcept>
#include <utility>

#include "pulsegate/http/observability.h"

namespace pulsegate::http {

UpstreamLease::UpstreamLease(UpstreamLease&& other) noexcept
    : connection_(std::move(other.connection_)),
      owner_(std::move(other.owner_)),
      explicitly_returned_(other.explicitly_returned_) {
    other.explicitly_returned_ = true;
}

UpstreamLease& UpstreamLease::operator=(UpstreamLease&& other) noexcept {
    if (this == &other) return *this;
    abandon();
    connection_ = std::move(other.connection_);
    owner_ = std::move(other.owner_);
    explicitly_returned_ = other.explicitly_returned_;
    other.explicitly_returned_ = true;
    return *this;
}

UpstreamLease::~UpstreamLease() {
    abandon();
}

void UpstreamLease::attachOwner(std::weak_ptr<UpstreamPool> owner) noexcept {
    owner_ = std::move(owner);
}

void UpstreamLease::markReturned() noexcept {
    explicitly_returned_ = true;
    owner_.reset();
}

void UpstreamLease::abandon() noexcept {
    if (!connection_ || explicitly_returned_) return;
    explicitly_returned_ = true;
    if (const auto owner = owner_.lock()) {
        owner->discard(UpstreamLease(std::move(connection_)), DiscardReason::LeaseAbandoned);
    } else {
        connection_.reset();
    }
    owner_.reset();
}

UpstreamPoolPolicy::UpstreamPoolPolicy(PoolLimits limits) : limits_(limits) {
    if (limits_.max_connections == 0 || limits_.max_idle_connections == 0 ||
        limits_.max_idle_connections > limits_.max_connections || limits_.max_reuses == 0 ||
        limits_.idle_timeout <= std::chrono::milliseconds::zero() ||
        limits_.max_lifetime <= std::chrono::milliseconds::zero()) {
        throw std::invalid_argument("upstream pool limits are invalid");
    }
}

UpstreamLease UpstreamPoolPolicy::acquire() {
    const auto now = std::chrono::steady_clock::now();
    while (!idle_.empty()) {
        auto connection = std::move(idle_.back());
        idle_.pop_back();
        if (reusable(*connection)) {
            connection->last_used_at = now;
            ++busy_;
            return UpstreamLease(std::move(connection));
        }
    }
    if (busy_ + idle_.size() >= limits_.max_connections) {
        return {};
    }
    auto connection =
        std::make_shared<UpstreamConnectionRecord>(UpstreamConnectionRecord{.id = next_id_++,
                                                                            .reuse_count = 0,
                                                                            .created_at = now,
                                                                            .last_used_at = now,
                                                                            .open = true,
                                                                            .transport = {}});
    ++busy_;
    return UpstreamLease(std::move(connection));
}

void UpstreamPoolPolicy::releaseReusable(UpstreamLease lease) {
    if (!lease.valid()) return;
    --busy_;
    auto connection = std::move(lease.connection_);
    ++connection->reuse_count;
    connection->last_used_at = std::chrono::steady_clock::now();
    if (reusable(*connection) && idle_.size() < limits_.max_idle_connections) {
        idle_.push_back(std::move(connection));
    }
}

void UpstreamPoolPolicy::discard(UpstreamLease lease, DiscardReason) {
    if (!lease.valid()) return;
    --busy_;
    lease.connection_->open = false;
}

void UpstreamPoolPolicy::pruneIdle() {
    std::erase_if(idle_, [this](const auto& connection) { return !reusable(*connection); });
}

std::size_t UpstreamPoolPolicy::idleCount() const noexcept {
    return idle_.size();
}
std::size_t UpstreamPoolPolicy::busyCount() const noexcept {
    return busy_;
}
std::size_t UpstreamPoolPolicy::createdCount() const noexcept {
    return next_id_ - 1;
}

bool UpstreamPoolPolicy::reusable(const UpstreamConnectionRecord& connection) const noexcept {
    return connection.open && connection.reuse_count < limits_.max_reuses &&
           std::chrono::steady_clock::now() - connection.created_at < limits_.max_lifetime &&
           std::chrono::steady_clock::now() - connection.last_used_at < limits_.idle_timeout;
}

UpstreamPool::UpstreamPool(net::asio::io_context::executor_type executor, PoolLimits limits)
    : base_executor_(executor),
      strand_(net::asio::make_strand(base_executor_)),
      policy_(limits),
      limits_(limits),
      cleanup_timer_(strand_) {}

UpstreamPool::UpstreamPool(net::asio::io_context::executor_type executor, UpstreamEndpoint endpoint,
                           PoolLimits limits)
    : base_executor_(executor),
      strand_(net::asio::make_strand(base_executor_)),
      policy_(limits),
      limits_(limits),
      endpoint_(std::move(endpoint)),
      cleanup_timer_(strand_) {}

void UpstreamPool::releaseReusable(UpstreamLease lease) {
    returnLease(std::move(lease), std::nullopt);
}

void UpstreamPool::discard(UpstreamLease lease, DiscardReason reason) {
    returnLease(std::move(lease), reason);
}

void UpstreamPool::returnLease(UpstreamLease lease, std::optional<DiscardReason> reason) {
    if (!lease.valid()) return;
    const auto self = shared_from_this();
    net::asio::post(strand_, [self, lease = std::move(lease), reason]() mutable {
        lease.markReturned();
        if (reason || self->stopping_) {
            if (lease.connection_->transport) lease.connection_->transport->cancelAndClose();
            self->policy_.discard(std::move(lease), reason.value_or(DiscardReason::PoolStopping));
        } else {
            self->policy_.releaseReusable(std::move(lease));
        }
        if (self->stopping_ || self->waiters_.empty()) return;
        auto next = self->policy_.acquire();
        if (!next.valid()) return;
        self->attachTransport(next);
        next.attachOwner(self);
        self->completeWaiter(self->waiters_.front(), {}, std::move(next));
    });
}

void UpstreamPool::enqueue(std::shared_ptr<Waiter> waiter,
                           std::shared_ptr<Observability> observability) {
    waiters_.push_back(waiter);
    waiter->observability = std::move(observability);
    if (waiter->observability) {
        waiter->queued_at = std::chrono::steady_clock::now();
        waiter->observability->metrics().waiterStarted();
    }
}

// Own the waiter across erase, including when the caller passed waiters_.front().
void UpstreamPool::completeWaiter(std::shared_ptr<Waiter> waiter, net::ErrorCode error,
                                  UpstreamLease lease) {
    if (waiter->done) return;
    waiter->done = true;
    waiter->timer->cancel();
    std::erase(waiters_, waiter);
    if (waiter->observability) {
        waiter->observability->metrics().waiterFinished(std::chrono::steady_clock::now() -
                                                        waiter->queued_at);
    }
    waiter->complete(error, std::move(lease));
}

void UpstreamPool::attachTransport(UpstreamLease& lease) {
    if (!endpoint_ || !lease.connection_ || lease.connection_->transport) return;
    lease.connection_->transport = std::make_shared<UpstreamConnection>(base_executor_, *endpoint_);
}

void UpstreamPool::stop() {
    const auto self = shared_from_this();
    net::asio::post(strand_, [self] {
        if (self->stopping_) return;
        self->stopping_ = true;
        self->cleanup_timer_.cancel();
        while (!self->waiters_.empty()) {
            self->completeWaiter(self->waiters_.front(),
                                 net::ErrorCode(net::asio::error::operation_aborted), {});
        }
    });
}

void UpstreamPool::scheduleCleanup() {
    if (stopping_ || cleanup_scheduled_) return;
    cleanup_scheduled_ = true;
    cleanup_timer_.expires_after(limits_.idle_timeout);
    cleanup_timer_.async_wait([weak = weak_from_this()](const net::ErrorCode& error) {
        if (error) return;
        if (const auto self = weak.lock()) {
            self->cleanup_scheduled_ = false;
            self->policy_.pruneIdle();
            self->scheduleCleanup();
        }
    });
}

}  // namespace pulsegate::http
