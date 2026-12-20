// A fixed-size pool of worker threads.
//
// Tasks run in the order they were submitted (FIFO), each exactly once, on
// whichever worker is free. Every member function may be called from any
// thread at the same time as any other, except where a comment says not to.
#pragma once

#include <condition_variable>
#include <cstddef>
#include <deque>
#include <functional>
#include <future>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <utility>
#include <vector>

namespace detail {
template <class R, class F>
void fulfil(std::promise<R>& p, F& f) {
    try {
        p.set_value(f());
    } catch (...) {
        p.set_exception(std::current_exception());
    }
}
template <class F>
void fulfil(std::promise<void>& p, F& f) {
    try {
        f();
        p.set_value();
    } catch (...) {
        p.set_exception(std::current_exception());
    }
}
}  // namespace detail

class ThreadPool {
public:
    // Starts `threads` workers. Zero is std::invalid_argument.
    explicit ThreadPool(std::size_t threads);

    // The same as shutdown().
    ~ThreadPool();

    ThreadPool(const ThreadPool&) = delete;
    ThreadPool& operator=(const ThreadPool&) = delete;

    // Queues f and returns a future for its result. If f throws, the
    // exception is kept in the future -- get() rethrows it -- and the worker
    // goes on to the next task. Once shutdown() has begun, submit() throws
    // std::runtime_error and queues nothing.
    template <class F>
    auto submit(F f) -> std::future<decltype(f())> {
        using R = decltype(f());
        auto promise = std::make_shared<std::promise<R>>();
        auto future = promise->get_future();
        enqueue([promise, f]() mutable { detail::fulfil(*promise, f); });
        return future;
    }

    // Stops accepting tasks, runs every task already queued, then joins the
    // workers. Calling it again, or from several threads at once, is fine:
    // every call returns only once the workers have been joined. Not to be
    // called from inside a task.
    void shutdown();

    // Blocks until no task is queued and none is running. Returns at once if
    // the pool is idle. Not to be called from inside a task.
    void wait_idle();

    // How many tasks have finished so far, those that threw included.
    std::size_t completed() const;

private:
    void enqueue(std::function<void()> job);
    void work();

    mutable std::mutex mutex_;
    std::condition_variable wake_;
    std::condition_variable idle_;
    std::mutex join_;
    std::deque<std::function<void()>> queue_;
    std::vector<std::thread> workers_;
    bool stopping_ = false;
    std::size_t running_ = 0;
    std::size_t completed_ = 0;
    bool joined_ = false;
};
