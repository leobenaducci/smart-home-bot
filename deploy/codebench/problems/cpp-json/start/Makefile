CXX ?= g++
CXXFLAGS ?= -std=c++17 -Wall -Wextra -Werror -g -fsanitize=address,undefined -fno-sanitize-recover=all

test: build/test_json
	./build/test_json

build/test_json: tests/test_json.cpp tests/check.hpp json.hpp json.cpp
	mkdir -p build
	$(CXX) $(CXXFLAGS) -I. -o $@ tests/test_json.cpp json.cpp

clean:
	rm -rf build

.PHONY: test clean
