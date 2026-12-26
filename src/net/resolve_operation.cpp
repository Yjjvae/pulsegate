#include "pulsegate/net/resolve_operation.h"

#include <algorithm>
#include <array>
#include <boost/asio/execution_context.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <condition_variable>
#include <list>
#include <mutex>
#include <thread>
#include <utility>
#include <vector>

#include "pulsegate/runtime/scope_exit.h"

namespace pulsegate::net {
namespace {

using Results = tcp::resolver::results_type;
using Completion = std::function<void(ErrorCode, Results)>;

// Only the scheduling identity is folded; pass the original host and service
// unchanged to the system resolver, including its NSS/search-domain semantics.
std::string hostGroup(std::string host) {
    for (auto& ch : host)
        if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch - 'A' + 'a');
    return host;
}

// One service per application's io_context, shared by proxy, probes and quota
// lookups. The arguments come from validated local configuration, not HTTP Host.
// Each admitted lookup keeps a waiter only until its caller completes/cancels;
// a queued job with no waiters is removed. An executing job retains its host
// slot even after the last waiter cancels: getaddrinfo cannot be interrupted.
class DnsResolverService final : public asio::execution_context::service {
   public:
    static asio::execution_context::id id;

    explicit DnsResolverService(asio::execution_context& context)
        : asio::execution_context::service(context) {}

    ~DnsResolverService() override {
        shutdown();
    }

    // Returns a cancellation subscription, or empty during shutdown.
    std::function<void()> subscribe(const std::string& host, const std::string& service_name,
                                    asio::any_io_executor executor, Completion completion) {
        startWorkers();
        auto waiter = std::make_shared<Waiter>(Waiter{std::move(executor), std::move(completion)});
        std::scoped_lock lock(mutex_);
        if (stopping_) return {};
        const auto found = std::find_if(jobs_.begin(), jobs_.end(), [&](const auto& job) {
            return job->host == host && job->service == service_name;
        });
        auto job = found != jobs_.end()
                       ? *found
                       : std::make_shared<Job>(Job{host, service_name, hostGroup(host), {}, false});
        // Make the handle before publishing the waiter so allocation failure
        // cannot leave an unowned subscription behind.
        std::function<void()> cancel = [this, weak_job = std::weak_ptr<Job>(job),
                                        weak_waiter = std::weak_ptr<Waiter>(waiter)] {
            if (const auto j = weak_job.lock()) {
                if (const auto w = weak_waiter.lock()) unsubscribe(j, w);
            }
        };
        job->waiters.push_back(std::move(waiter));
        if (found == jobs_.end()) jobs_.push_back(std::move(job));
        ready_.notify_all();
        return cancel;
    }

   private:
    struct Waiter {
        asio::any_io_executor executor;
        Completion completion;
    };
    struct Job {
        std::string host;
        std::string service;
        std::string group;
        std::vector<std::shared_ptr<Waiter>> waiters;
        bool running;
    };
    struct Worker {
        // Synchronous resolver on a private context: unlike async_resolve on
        // the application context, it calls getaddrinfo on this worker itself.
        asio::io_context context;
        tcp::resolver resolver{context};
        std::thread thread;
        std::shared_ptr<Job> active;
    };
    using Jobs = std::list<std::shared_ptr<Job>>;

    // use_service may construct losing temporary services during a concurrent
    // first use. Start exactly two threads only on the registered instance,
    // before acquiring a subscription lock.
    void startWorkers() {
        std::call_once(start_once_, [this] {
            {
                std::scoped_lock lock(mutex_);
                if (stopping_) return;
            }
            try {
                for (auto& worker : workers_)
                    worker.thread = std::thread([this, entry = &worker] { run(*entry); });
            } catch (...) {
                shutdown();
                throw;
            }
        });
    }

    void unsubscribe(const std::shared_ptr<Job>& job, const std::shared_ptr<Waiter>& waiter) {
        std::scoped_lock lock(mutex_);
        const auto found = std::find(jobs_.begin(), jobs_.end(), job);
        if (found == jobs_.end()) return;
        std::erase(job->waiters, waiter);
        if (!job->running && job->waiters.empty()) jobs_.erase(found);
        ready_.notify_all();
    }

    // Oldest eligible job wins. A running hostname cannot occupy both workers,
    // even if its port differs, and cannot block other eligible queued names.
    Jobs::iterator nextReady() {
        return std::find_if(jobs_.begin(), jobs_.end(), [&](const auto& job) {
            return !job->running &&
                   std::none_of(workers_.begin(), workers_.end(), [&](const auto& worker) {
                       return worker.active && worker.active->group == job->group;
                   });
        });
    }

    void run(Worker& worker) {
        for (;;) {
            std::shared_ptr<Job> job;
            {
                std::unique_lock lock(mutex_);
                ready_.wait(lock, [&] { return stopping_ || nextReady() != jobs_.end(); });
                if (stopping_) return;
                job = *nextReady();
                job->running = true;
                worker.active = job;
            }
            ErrorCode error;
            Results results;
            try {
                results = worker.resolver.resolve(job->host, job->service, error);
            } catch (const boost::system::system_error& failure) {
                error = failure.code();
            } catch (...) {
                error = boost::system::errc::make_error_code(boost::system::errc::io_error);
            }
            {
                // Hold the service lock through posting, so shutdown cannot
                // destroy the owner context while a worker is posting into it.
                std::scoped_lock lock(mutex_);
                worker.active.reset();
                if (stopping_) return;
                const auto found = std::find(jobs_.begin(), jobs_.end(), job);
                jobs_.erase(found);
                for (const auto& waiter : job->waiters) {
                    asio::post(waiter->executor,
                               [waiter, error, results] { waiter->completion(error, results); });
                }
            }
            ready_.notify_all();
        }
    }

    void shutdown() override {
        {
            std::scoped_lock lock(mutex_);
            stopping_ = true;
            for (const auto& job : jobs_) job->waiters.clear();
            jobs_.clear();
        }
        ready_.notify_all();
        // OS getaddrinfo remains non-cancellable, just as with Asio's original
        // resolver service. Do not detach workers or access a destroyed context.
        for (auto& worker : workers_)
            if (worker.thread.joinable()) worker.thread.join();
    }

    std::once_flag start_once_;
    std::mutex mutex_;
    std::condition_variable ready_;
    Jobs jobs_;
    bool stopping_{false};
    std::array<Worker, 2> workers_;
};

asio::execution_context::id DnsResolverService::id;

}  // namespace

ResolveOperation::ResolveOperation(asio::any_io_executor executor)
    : wake_(std::move(executor), asio::steady_timer::time_point::max()) {}

Awaitable<tcp::resolver::results_type> ResolveOperation::resolve(const std::string& host,
                                                                 const std::string& service,
                                                                 ErrorCode& error) {
    // Includes cancellation that throws before async_wait is initiated and any
    // other coroutine unwind; install before publishing the subscription.
    const auto finish = runtime::makeScopeExit([this] {
        done_ = true;
        if (cancel_lookup_) std::exchange(cancel_lookup_, {})();
    });
    if (!done_) {
        auto executor = wake_.get_executor();
        auto& resolver_service = asio::use_service<DnsResolverService>(executor.context());
        cancel_lookup_ = resolver_service.subscribe(
            host, service, executor, [weak = weak_from_this()](ErrorCode ec, Results results) {
                if (auto self = weak.lock(); self && !self->done_) {
                    self->done_ = true;
                    self->error_ = ec;
                    self->results_ = std::move(results);
                    self->wake_.cancel();
                }
            });
        if (cancel_lookup_) {
            ErrorCode ignored;
            co_await wake_.async_wait(asio::redirect_error(use_awaitable, ignored));
        }
    }
    error = error_;
    co_return std::move(results_);
}

void ResolveOperation::cancel() {
    if (done_) return;
    done_ = true;
    if (cancel_lookup_) std::exchange(cancel_lookup_, {})();
    wake_.cancel();
}

}  // namespace pulsegate::net
