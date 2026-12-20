// A strict JSON (RFC 8259) parser and a compact writer.
//
// parse() accepts exactly one JSON text, optionally surrounded by whitespace
// (space, tab, newline, carriage return -- nothing else). Anything else is a
// ParseError. In detail:
//
//   * Literals: true, false, null. Lower case only.
//   * Numbers: -?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?  and nothing
//     else: no leading +, no leading zeros, no bare "." at either end, no
//     NaN or Infinity. A number too large for a double (it would be infinite)
//     is an error; one too small becomes the nearest double, which may be 0.
//   * Strings: the escapes \" \\ \/ \b \f \n \r \t and \uXXXX (any case of
//     hex). A \u escape of a UTF-16 high surrogate (D800-DBFF) must be
//     followed at once by a \u escape of a low surrogate (DC00-DFFF); the
//     pair is one code point. A lone surrogate of either kind is an error.
//     Bytes below 0x20 must be escaped. Every other byte is copied as it is,
//     and must be well-formed UTF-8 (RFC 3629: no overlong forms, no
//     surrogates, nothing above U+10FFFF). The value holds UTF-8.
//   * Objects: keys are strings; a key that appears twice in one object is
//     an error.
//   * Nesting: at most 256 arrays/objects deep. A top-level [] is depth 1;
//     [[...256 deep...]] is fine and one more is an error.
//
// Every ParseError carries `offset`: the byte offset into the input of the
// first byte at which the input stops being the beginning of some valid
// JSON text. Running out of input reports the input's length. So "[1,]" is
// 3 (the "]"), "tru" is 3, "trUe" is 2, "01" is 1, "1." is 2, "[1 2]" is 3.
// Five errors are not about one byte, and report where their thing starts:
//
//   * a lone surrogate: the backslash of its \u escape (for a high one not
//     followed by a low one, the high one's backslash);
//   * ill-formed UTF-8: the first byte of the ill-formed sequence;
//   * a duplicate key: the key's opening quote;
//   * too deep: the bracket or brace that opens the level past 256;
//   * a number too large: the number's first byte.
//
// dump() writes a value back with no whitespace at all:
//
//   * Objects in key order (std::map's, i.e. bytewise), arrays in order.
//   * Numbers: a whole number whose magnitude is below 1e15 is written as an
//     integer with no decimal point ("3", "-12"); negative zero is "0".
//     Every other number is written as printf's "%.17g" writes it. A NaN or
//     an infinity cannot be written: dump() throws std::domain_error.
//   * Strings: " and \ are escaped as \" and \; the control bytes 0x08,
//     0x0C, 0x0A, 0x0D and 0x09 as \b \f \n \r \t; every other byte below
//     0x20 as \u00XX with lower-case hex. Everything else, "/" and non-ASCII
//     included, is written as it is.
#pragma once

#include <cstddef>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

struct Value {
    enum class Kind { Null, Bool, Number, String, Array, Object };
    Kind kind = Kind::Null;
    bool boolean = false;
    double number = 0;
    std::string string;
    std::vector<Value> array;
    std::map<std::string, Value> object;
};

struct ParseError : std::runtime_error {
    ParseError(const std::string& what, std::size_t offset);
    std::size_t offset;
};

Value parse(const std::string& text);
std::string dump(const Value& value);
