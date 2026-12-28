#include "pulsegate/http/downstream_frame.h"

#include <gtest/gtest.h>

#include <algorithm>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <limits>
#include <string_view>
#include <vector>

namespace pulsegate::http {
namespace {
namespace asio = boost::asio;
using Error = boost::system::error_code;

// Deliberately defers reading the buffer contents until the event loop runs.
// Only copy descriptors here, just like a real asynchronous stream.
class ShortWriter {
   public:
    using executor_type = asio::io_context::executor_type;
    ShortWriter(asio::io_context& io, std::size_t limit,
                std::size_t abort_at = std::numeric_limits<std::size_t>::max())
        : io_(io), limit_(limit), abort_at_(abort_at) {}
    executor_type get_executor() {
        return io_.get_executor();
    }

    template <class Buffers, class Handler>
    void async_write_some(const Buffers& buffers, Handler&& handler) {
        std::vector<asio::const_buffer> view(asio::buffer_sequence_begin(buffers),
                                             asio::buffer_sequence_end(buffers));
        asio::post(
            io_, [this, view = std::move(view), h = std::forward<Handler>(handler)]() mutable {
                ++calls;
                const auto n = std::min({asio::buffer_size(view), limit_, abort_at_ - wire.size()});
                const auto old = wire.size();
                wire.resize(old + n);
                asio::buffer_copy(asio::buffer(wire.data() + old, n), view);
                const Error error =
                    wire.size() == abort_at_ ? Error(asio::error::operation_aborted) : Error{};
                std::move(h)(error, n);
            });
    }

    std::size_t calls{0};
    std::string wire;

   private:
    asio::io_context& io_;
    std::size_t limit_;
    std::size_t abort_at_;
};

DownstreamFrame movedChunk(std::string body) {
    auto source = DownstreamFrame::chunk(std::move(body));
    auto moved = std::move(source);
    return moved;
}

TEST(DownstreamFrameTest, MovedOwnersSurviveDeferredShortWritesAcrossAllThreeBuffers) {
    const auto check = [](const std::string& body, std::string_view prefix, std::size_t limit) {
        auto frame = movedChunk(body);
        const auto segments = frame.buffers();
        ASSERT_EQ(segments[0].size(), prefix.size());
        ASSERT_EQ(segments[1].size(), body.size());
        ASSERT_EQ(segments[2].size(), 2U);
        const auto expected = std::string(prefix) + body + "\r\n";
        EXPECT_EQ(frame.wireSize(), expected.size());

        asio::io_context io;
        ShortWriter stream(io, limit);
        unsigned completions = 0;
        frame.asyncWriteTo(stream, [&](Error error, std::size_t n) {
            EXPECT_FALSE(error);
            EXPECT_EQ(n, expected.size());
            ++completions;
        });
        EXPECT_EQ(completions, 0U);
        io.run();
        EXPECT_EQ(completions, 1U);
        EXPECT_GT(stream.calls, 1U);
        EXPECT_EQ(stream.wire, expected);
    };
    check(std::string("A\0B", 3), "3\r\n", 1);
    std::string large(4096, 'a');
    large[128] = '\0';
    check(large, "1000\r\n", 7);
}

TEST(DownstreamFrameTest, PartialFailureInPrefixBodyOrSuffixNeverReplaysOrFinishesFrame) {
    const std::string expected = "5\r\nabcde\r\n";
    for (const auto stop : {1U, 5U, 9U}) {
        SCOPED_TRACE(stop);
        auto frame = movedChunk("abcde");
        asio::io_context io;
        ShortWriter stream(io, 2, stop);
        unsigned completions = 0;
        frame.asyncWriteTo(stream, [&](Error error, std::size_t n) {
            EXPECT_EQ(error, asio::error::operation_aborted);
            EXPECT_EQ(n, stop);
            ++completions;
        });
        io.run();
        EXPECT_EQ(completions, 1U);
        EXPECT_EQ(stream.calls, (stop + 1U) / 2U);
        EXPECT_EQ(stream.wire, expected.substr(0, stop));
    }
}

}  // namespace
}  // namespace pulsegate::http
