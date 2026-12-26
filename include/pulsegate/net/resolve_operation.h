#pragma once

#include <boost/asio/steady_timer.hpp>
#include <functional>
#include <memory>
#include <string>

#include "pulsegate/net/asio_types.h"

namespace pulsegate::net {

// Single lookup. Start and cancel on the caller's strand. The caller owns the
// operation until resolve() returns, even if the OS lookup is still running.
class ResolveOperation : public std::enable_shared_from_this<ResolveOperation> {
   public:
    explicit ResolveOperation(asio::any_io_executor executor);
    Awaitable<tcp::resolver::results_type> resolve(const std::string& host,
                                                   const std::string& service, ErrorCode& error);
    void cancel();

   private:
    std::function<void()> cancel_lookup_;
    asio::steady_timer wake_;
    tcp::resolver::results_type results_;
    ErrorCode error_{asio::error::operation_aborted};
    bool done_{false};
};

}  // namespace pulsegate::net
