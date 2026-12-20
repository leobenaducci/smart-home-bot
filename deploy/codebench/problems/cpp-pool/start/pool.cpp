#include "pool.hpp"

ThreadPool::ThreadPool(std::size_t threads) {
    for (std::size_t i = 0; i < threads; ++i) workers_.emplace_back([this] { work(); });
}

ThreadPool::~ThreadPool() { shutdown(); }

void ThreadPool::enqueue(std::function<void()> job) {
    queue_.push_back(std::move(job));
    wake_.notify_one();
}

void ThreadPool::work() {
    for (;;) {
        std::function<void()> job;
        {
            std::unique_lock<std::mutex> lock(mutex_);
            if (queue_.empty() && !stopping_) wake_.wait(lock);
            if (stopping_) return;
            job = std::move(queue_.front());
            queue_.pop_front();
        }
        job();
        ++completed_;
    }
}

void ThreadPool::shutdown() {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        stopping_ = true;
    }
    wake_.notify_all();
    for (auto& w : workers_) w.join();
}

void ThreadPool::wait_idle() {
    for (;;) {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (queue_.empty()) return;
        }
        std::this_thread::yield();
    }
}

std::size_t ThreadPool::completed() const { return completed_; }
