CXX ?= g++
CXXFLAGS ?= -std=c++17 -Wall -Wextra -Werror -g -O1 -pthread -fsanitize=thread
# A hang is a failure too: a pool that never wakes up never finishes.
RUN ?= timeout 60

test: build/test_pool
	$(RUN) ./build/test_pool

build/test_pool: tests/test_pool.cpp tests/check.hpp pool.hpp pool.cpp
	mkdir -p build
	$(CXX) $(CXXFLAGS) -I. -o $@ tests/test_pool.cpp pool.cpp

clean:
	rm -rf build

.PHONY: test clean
