#include "json.hpp"

ParseError::ParseError(const std::string& what, std::size_t at)
    : std::runtime_error(what + " at offset " + std::to_string(at)), offset(at) {}

Value parse(const std::string& text) {
    (void)text;
    throw std::logic_error("parse: not implemented");
}

std::string dump(const Value& value) {
    (void)value;
    throw std::logic_error("dump: not implemented");
}
