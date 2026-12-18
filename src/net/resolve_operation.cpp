#include "pulsegate/net/resolve_operation.h"

#include <utility>

namespace pulsegate::net {

ResolveOperation::ResolveOperation(asio::any_io_executor executor)
    : resolver_(executor), wake_(executor, asio::steady_timer::time_point::max()) {}

Awaitable<tcp::resolver::results_type> ResolveOperation::resolve(const std::string& host,
                                                                 const std::string& service,
                                                                 ErrorCode& error) {
    // The owner's deadline and the DNS callback share a strand. Wait on a
    // separate signal because resolver.cancel() cannot interrupt getaddrinfo.
    resolver_.async_resolve(
        host, service,
        [weak = weak_from_this()](ErrorCode ec, tcp::resolver::results_type results) {
            if (auto self = weak.lock(); self && !self->done_) {
                self->done_ = true;
                self->error_ = ec;
                self->results_ = std::move(results);
                self->wake_.cancel();
            }
        });
    ErrorCode ignored;
    co_await wake_.async_wait(asio::redirect_error(use_awaitable, ignored));
    error = error_;
    co_return std::move(results_);
}

void ResolveOperation::cancel() {
    if (done_) return;
    done_ = true;
    wake_.cancel();
    resolver_.cancel();
}

}  // namespace pulsegate::net
