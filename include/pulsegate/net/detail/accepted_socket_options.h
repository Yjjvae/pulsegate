#pragma once

#include "pulsegate/net/asio_types.h"
#include "pulsegate/runtime/coroutine_guard.h"

namespace pulsegate::net::detail {

// Listener calls this on each newly accepted TCP socket, on its accept strand,
// before transferring ownership to the session. A failed optimization is
// best-effort: the socket's existing behavior is preserved, and the listener
// reports at most the first failure through its existing error sink.
void enableAcceptedSocketNoDelay(tcp::socket& socket, bool& reported_failure,
                                 const runtime::CoroutineErrorHandler& on_error);

}  // namespace pulsegate::net::detail
