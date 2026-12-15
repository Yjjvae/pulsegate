#include "pulsegate/http/circuit_breaker.h"

#include <stdexcept>

namespace pulsegate::http {

CircuitBreaker::CircuitBreaker(CircuitBreakerLimits limits) : limits_(limits) {
    if (limits_.failure_threshold == 0 || limits_.cooldown <= std::chrono::milliseconds::zero() ||
        limits_.half_open_max_probes == 0) {
        throw std::invalid_argument("circuit breaker limits must be positive");
    }
}

bool CircuitBreaker::allowRequest(std::chrono::steady_clock::time_point now) {
    return admit(now).has_value();
}

std::optional<std::uint64_t> CircuitBreaker::admit(std::chrono::steady_clock::time_point now) {
    std::scoped_lock lock(mutex_);
    if (state_ == CircuitState::Open) {
        if (now < retry_at_) return std::nullopt;
        state_ = CircuitState::HalfOpen;
        probes_in_flight_ = 0;
    }
    if (state_ == CircuitState::HalfOpen) {
        if (probes_in_flight_ >= limits_.half_open_max_probes) return std::nullopt;
        ++probes_in_flight_;
    }
    return generation_;
}

void CircuitBreaker::settle(std::uint64_t generation, Outcome outcome,
                            std::chrono::steady_clock::time_point now) {
    std::scoped_lock lock(mutex_);
    if (generation == generation_) apply(outcome, now);
}

void CircuitBreaker::recordSuccess() {
    std::scoped_lock lock(mutex_);
    apply(Outcome::Success, std::chrono::steady_clock::now());
}

void CircuitBreaker::recordFailure(std::chrono::steady_clock::time_point now) {
    std::scoped_lock lock(mutex_);
    apply(Outcome::Failure, now);
}

void CircuitBreaker::recordNeutral() noexcept {
    std::scoped_lock lock(mutex_);
    apply(Outcome::Neutral, std::chrono::steady_clock::now());
}

void CircuitBreaker::apply(Outcome outcome, std::chrono::steady_clock::time_point now) {
    if (state_ == CircuitState::Open) return;
    if (outcome == Outcome::Neutral) {
        if (state_ == CircuitState::HalfOpen && probes_in_flight_ > 0) --probes_in_flight_;
        return;
    }
    if (outcome == Outcome::Failure) {
        if (state_ == CircuitState::HalfOpen ||
            ++consecutive_failures_ >= limits_.failure_threshold)
            open(now);
        return;
    }
    if (state_ == CircuitState::HalfOpen) ++generation_;
    consecutive_failures_ = 0;
    probes_in_flight_ = 0;
    state_ = CircuitState::Closed;
    retry_at_ = {};
}

CircuitBreakerSnapshot CircuitBreaker::snapshot() const {
    std::scoped_lock lock(mutex_);
    return {.state = state_,
            .consecutive_failures = consecutive_failures_,
            .probes_in_flight = probes_in_flight_,
            .retry_at = retry_at_};
}

CircuitState CircuitBreaker::state() const {
    return snapshot().state;
}

void CircuitBreaker::open(std::chrono::steady_clock::time_point now) noexcept {
    ++generation_;
    state_ = CircuitState::Open;
    consecutive_failures_ = 0;
    probes_in_flight_ = 0;
    retry_at_ = now + limits_.cooldown;
}

}  // namespace pulsegate::http
