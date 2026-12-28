#pragma once

#include <array>
#include <boost/asio/buffer.hpp>
#include <boost/asio/write.hpp>
#include <charconv>
#include <cstddef>
#include <limits>
#include <string>
#include <utility>

namespace pulsegate::http {

// Owns the wire bytes, not pointers into a movable string or prefix.
// Keep the owner alive and stationary from write initiation through completion.
class DownstreamFrame {
   public:
    explicit DownstreamFrame(std::string bytes) : bytes_(std::move(bytes)) {}
    DownstreamFrame(DownstreamFrame&&) noexcept = default;
    DownstreamFrame(const DownstreamFrame&) = delete;

    static DownstreamFrame chunk(std::string body) {
        DownstreamFrame frame(std::move(body));
        auto* const first = frame.prefix_.data();
        auto* end =
            std::to_chars(first, first + frame.prefix_.size() - 2, frame.bytes_.size(), 16).ptr;
        *end++ = '\r';
        *end++ = '\n';
        frame.prefix_size_ = static_cast<std::size_t>(end - first);
        return frame;
    }

    [[nodiscard]] std::size_t wireSize() const noexcept {
        return bytes_.size() + (prefix_size_ ? prefix_size_ + 2 : 0);
    }

    using Buffers = std::array<boost::asio::const_buffer, 3>;
    [[nodiscard]] Buffers buffers() const& noexcept {
        if (prefix_size_ == 0) return {boost::asio::buffer(bytes_), {}, {}};
        return {boost::asio::buffer(prefix_.data(), prefix_size_), boost::asio::buffer(bytes_),
                boost::asio::buffer("\r\n", 2)};
    }
    Buffers buffers() const&& = delete;

    template <class Stream, class CompletionToken>
    auto asyncWriteTo(Stream& stream, CompletionToken&& token) const& {
        // Keep the contiguous path for response headers and the terminating chunk.
        if (!prefix_size_)
            return boost::asio::async_write(stream, boost::asio::buffer(bytes_),
                                            std::forward<CompletionToken>(token));
        return boost::asio::async_write(stream, buffers(), std::forward<CompletionToken>(token));
    }
    template <class Stream, class CompletionToken>
    void asyncWriteTo(Stream&, CompletionToken&&) const&& = delete;

   private:
    std::string bytes_;
    static constexpr std::size_t kMaxHexDigits = (std::numeric_limits<std::size_t>::digits + 3) / 4;
    std::array<char, kMaxHexDigits + 2> prefix_{};
    std::size_t prefix_size_{0};
};

}  // namespace pulsegate::http
