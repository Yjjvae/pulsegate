#pragma once

#include <string>

#include "pulsegate/http/headers.h"

namespace pulsegate::http {

struct HttpResponse {
    int status_code{200};
    std::string reason{"OK"};
    Headers headers;
    std::string body;
    bool close_connection{false};
    // Set only by a streaming handler after it has written through the
    // Session-owned RequestContext output callback.
    bool already_written{false};
    // A streamed response failed after its first downstream write. Do not
    // turn incomplete framing into an orderly TLS stream termination.
    bool abort_stream{false};

    [[nodiscard]] std::string serialize(bool head_request) const;
};

enum class ParseResult;
[[nodiscard]] HttpResponse makeRequestError(ParseResult result);

}  // namespace pulsegate::http
