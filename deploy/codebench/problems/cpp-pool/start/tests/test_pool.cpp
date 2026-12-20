#include <atomic>
#include <chrono>
#include <stdexcept>
#include <string>

#include "check.hpp"
#include "pool.hpp"

int main() {
    {
        ThreadPool pool(4);
        auto a = pool.submit([] { return 6 * 7; });
        auto b = pool.submit([] { return std::string("pool"); });
        CHECK(a.get() == 42);
        CHECK(b.get() == "pool");
    }
    {
        // A task that throws hands the exception to its future.
        ThreadPool pool(2);
        auto bad = pool.submit([]() -> int { throw std::runtime_error("boom"); });
        auto good = pool.submit([] { return 1; });
        CHECK_THROWS(bad.get(), std::runtime_error);
        CHECK(good.get() == 1);
    }
    {
        ThreadPool pool(3);
        std::atomic<int> sum{0};
        for (int i = 1; i <= 100; ++i) pool.submit([&sum, i] { sum += i; });
        pool.wait_idle();
        CHECK(sum == 5050);
        CHECK(pool.completed() == 100);
    }
    {
        // Leaving scope runs what was queued.
        std::atomic<int> ran{0};
        {
            ThreadPool pool(1);
            for (int i = 0; i < 20; ++i)
                pool.submit([&ran] {
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    ++ran;
                });
        }
        CHECK(ran == 20);
    }
    CHECK_DONE();
}
