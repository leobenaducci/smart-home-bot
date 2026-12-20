#include <atomic>
#include <chrono>
#include <future>
#include <stdexcept>
#include <thread>
#include <vector>

#include "check.hpp"
#include "pool.hpp"

using namespace std::chrono_literals;

int main() {
    CHECK_THROWS(ThreadPool(0), std::invalid_argument);
    {
        // One worker: first in, first out.
        ThreadPool pool(1);
        std::vector<int> order;
        std::mutex m;
        for (int i = 0; i < 50; ++i)
            pool.submit([&, i] {
                std::lock_guard<std::mutex> g(m);
                order.push_back(i);
            });
        pool.wait_idle();
        bool in_order = order.size() == 50;
        for (int i = 0; in_order && i < 50; ++i) in_order = order[i] == i;
        CHECK(in_order);
    }
    {
        // wait_idle waits for the running task, not only for the queue.
        ThreadPool pool(2);
        std::atomic<bool> done{false};
        pool.submit([&] {
            std::this_thread::sleep_for(200ms);
            done = true;
        });
        std::this_thread::sleep_for(20ms);
        pool.wait_idle();
        CHECK(done);
        CHECK(pool.completed() == 1);
    }
    {
        // Idle: wait_idle returns at once, from several threads.
        ThreadPool pool(2);
        auto t0 = std::chrono::steady_clock::now();
        std::thread a([&] { pool.wait_idle(); }), b([&] { pool.wait_idle(); });
        a.join();
        b.join();
        CHECK(std::chrono::steady_clock::now() - t0 < 2s);
    }
    {
        // Shut down: queued tasks run, later submits are refused, and a second
        // shutdown -- from this thread or four at once -- is harmless.
        ThreadPool pool(2);
        std::atomic<int> ran{0};
        std::vector<std::future<void>> futures;
        for (int i = 0; i < 40; ++i)
            futures.push_back(pool.submit([&ran] {
                std::this_thread::sleep_for(1ms);
                ++ran;
            }));
        std::vector<std::thread> stoppers;
        for (int i = 0; i < 4; ++i) stoppers.emplace_back([&] { pool.shutdown(); });
        for (auto& t : stoppers) t.join();
        CHECK(ran == 40);
        bool all_ready = true;
        for (auto& f : futures) {
            try {
                f.get();
            } catch (...) {
                all_ready = false;
            }
        }
        CHECK(all_ready);
        CHECK_THROWS(pool.submit([] { return 1; }), std::runtime_error);
        pool.shutdown();
        CHECK(pool.completed() == 40);
    }
    {
        // Many submitters, many workers, throwing and not.
        ThreadPool pool(6);
        std::atomic<long> sum{0};
        std::atomic<int> threw{0};
        std::vector<std::thread> producers;
        std::mutex fm;
        std::vector<std::future<int>> futures;
        for (int p = 0; p < 8; ++p)
            producers.emplace_back([&, p] {
                for (int i = 0; i < 500; ++i) {
                    auto f = pool.submit([&sum, i, p]() -> int {
                        if ((i + p) % 97 == 0) throw std::logic_error("x");
                        sum += i;
                        return i;
                    });
                    std::lock_guard<std::mutex> g(fm);
                    futures.push_back(std::move(f));
                }
            });
        for (auto& t : producers) t.join();
        for (auto& f : futures) {
            try {
                f.get();
            } catch (const std::logic_error&) {
                ++threw;
            }
        }
        pool.wait_idle();
        long expected = 0;
        int expected_threw = 0;
        for (int p = 0; p < 8; ++p)
            for (int i = 0; i < 500; ++i) {
                if ((i + p) % 97 == 0) ++expected_threw;
                else expected += i;
            }
        CHECK(sum == expected);
        CHECK(threw == expected_threw);
        CHECK(pool.completed() == 4000);
    }
    {
        // Tasks that submit tasks.
        ThreadPool pool(3);
        std::atomic<int> leaves{0};
        for (int i = 0; i < 10; ++i)
            pool.submit([&] {
                for (int j = 0; j < 10; ++j) pool.submit([&] { ++leaves; });
            });
        // The outer tasks queue the inner ones before they finish, so the pool
        // is never idle in between.
        pool.wait_idle();
        CHECK(leaves == 100);
    }
    CHECK_DONE();
}
