#include <cmath>
#include <limits>
#include <string>

#include "check.hpp"
#include "json.hpp"

static std::size_t error_at(const std::string& text) {
    try {
        parse(text);
    } catch (const ParseError& e) {
        return e.offset;
    }
    return static_cast<std::size_t>(-1);
}

static std::string nest(int depth) { return std::string(depth, '[') + std::string(depth, ']'); }

int main() {
    // Literals and numbers, to the letter.
    CHECK(error_at("tru") == 3);
    CHECK(error_at("trUe") == 2);
    CHECK(error_at("True") == 0);
    CHECK(error_at("01") == 1);
    CHECK(error_at("[01]") == 2);
    CHECK(error_at("-") == 1);
    CHECK(error_at("-x") == 1);
    CHECK(error_at("1.") == 2);
    CHECK(error_at("1.e5") == 2);
    CHECK(error_at("1e") == 2);
    CHECK(error_at("1e+") == 3);
    CHECK(error_at("+1") == 0);
    CHECK(error_at(".5") == 0);
    CHECK(error_at("NaN") == 0);
    CHECK(error_at("[1e400]") == 1);
    CHECK(error_at("  -1E+999") == 2);
    CHECK(parse("1e-400").number == 0);
    CHECK_NEAR(parse("-0.0125E2").number, -1.25);
    CHECK(parse("  \t\r\n 7 \n").number == 7);
    CHECK(error_at("\f7") == 0);
    CHECK(error_at("7\v") == 1);

    // Strings: escapes, surrogates, control bytes, UTF-8.
    CHECK(parse("\"\\/\\b\\f\\r\\t\"").string == "/\b\f\r\t");
    CHECK(parse("\"\\u00E9\\u00e9\"").string == "\xc3\xa9\xc3\xa9");
    CHECK(parse("\"\\u20ac\"").string == "\xe2\x82\xac");
    CHECK(parse("\"\\ud83d\\ude00\"").string == "\xf0\x9f\x98\x80");
    CHECK(parse("\"\\uD834\\uDD1E\"").string == "\xf0\x9d\x84\x9e");
    CHECK(error_at("\"\\q\"") == 2);
    CHECK(error_at("\"\\u12g4\"") == 5);
    CHECK(error_at("\"ab\\ud83d\"") == 3);
    CHECK(error_at("\"\\ud83dx\"") == 1);
    CHECK(error_at("\"\\ud83d\\u0041\"") == 1);
    CHECK(error_at("\"x\\ude00\"") == 2);
    CHECK(error_at(std::string("\"a\x01\"")) == 2);
    CHECK(error_at("\"a\tb\"") == 2);
    CHECK(error_at("\"abc") == 4);
    CHECK(parse("\"\xc3\xa9\xe2\x82\xac\xf0\x9f\x98\x80\"").string == "\xc3\xa9\xe2\x82\xac\xf0\x9f\x98\x80");
    CHECK(error_at("\"ab\x80\"") == 3);            // a stray continuation byte
    CHECK(error_at("\"a\xc0\xaf\"") == 2);         // overlong "/"
    CHECK(error_at("\"a\xc3\"") == 2);             // cut short
    CHECK(error_at("\"\xe0\x80\xaf\"") == 1);      // overlong, three bytes
    CHECK(error_at("\"\xed\xa0\x80\"") == 1);      // a surrogate, encoded
    CHECK(error_at("\"\xf4\x90\x80\x80\"") == 1);  // above U+10FFFF
    CHECK(error_at("\"\xf5\x80\x80\x80\"") == 1);
    CHECK(error_at("\"ok\xe2\x82\"") == 3);

    // Objects.
    CHECK(error_at("{\"a\":1,\"b\":2,\"a\":3}") == 13);
    CHECK(error_at("{\"a\":{\"x\":1,\"x\":2}}") == 12);
    CHECK(parse("{\"a\":{\"x\":1},\"x\":2}").object.size() == 2);
    CHECK(error_at("{,}") == 1);
    CHECK(error_at("{\"a\" 1}") == 5);
    CHECK(error_at("{1:2}") == 1);
    CHECK(error_at("{\"a\":1,}") == 7);
    CHECK(error_at("[}") == 1);

    // Depth.
    CHECK(parse(nest(256)).kind == Value::Kind::Array);
    CHECK(error_at(nest(257)) == 256);
    CHECK(error_at(std::string(100000, '[')) == 256);
    CHECK(error_at("[{\"a\":" + std::string(300, '[')) == 260);

    // Writing.
    CHECK(dump(parse("-0")) == "0");
    CHECK(dump(parse("1e3")) == "1000");
    CHECK(dump(parse("123456789012345")) == "123456789012345");
    CHECK(dump(parse("1e15")) == "1000000000000000");
    CHECK(dump(parse("1e16")) == "10000000000000000");
    CHECK(dump(parse("0.1")) == "0.10000000000000001");
    CHECK(dump(parse("2.5e-7")) == "2.4999999999999999e-07");
    CHECK(dump(parse("\"a/b\\u0001\\u001f\\b\\f\\n\\r\\t\\\\\"")) == "\"a/b\\u0001\\u001f\\b\\f\\n\\r\\t\\\\\"");
    CHECK(dump(parse("\"\\u00e9\\ud83d\\ude00\"")) == "\"\xc3\xa9\xf0\x9f\x98\x80\"");
    CHECK(dump(parse("{\"b\":{},\"a\":[],\"B\":[{}]}")) == "{\"B\":[{}],\"a\":[],\"b\":{}}");
    {
        Value nan;
        nan.kind = Value::Kind::Number;
        nan.number = std::numeric_limits<double>::quiet_NaN();
        CHECK_THROWS(dump(nan), std::domain_error);
        Value inf = nan;
        inf.number = std::numeric_limits<double>::infinity();
        Value arr;
        arr.kind = Value::Kind::Array;
        arr.array.push_back(inf);
        CHECK_THROWS(dump(arr), std::domain_error);
    }
    {
        // Round trip.
        std::string text = "{\"k\":[1,-2.5,\"\\u0007\",null,true,{\"z\":\"\xe2\x82\xac\"}]}";
        CHECK(dump(parse(dump(parse(text)))) == dump(parse(text)));
    }
    CHECK_DONE();
}
