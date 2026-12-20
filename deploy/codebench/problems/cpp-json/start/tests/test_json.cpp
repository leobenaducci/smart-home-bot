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

int main() {
    {
        Value v = parse(" {\"b\": [1, 2.5, -3e2], \"a\": \"x\", \"c\": {\"t\": true, \"f\": false, \"n\": null}} ");
        CHECK(v.kind == Value::Kind::Object);
        CHECK(v.object.size() == 3);
        CHECK(v.object["b"].array.size() == 3);
        CHECK_NEAR(v.object["b"].array[1].number, 2.5);
        CHECK_NEAR(v.object["b"].array[2].number, -300);
        CHECK(v.object["a"].string == "x");
        CHECK(v.object["c"].object["t"].boolean);
        CHECK(v.object["c"].object["n"].kind == Value::Kind::Null);
    }
    CHECK(parse("\"a\\nb\\\"c\\u0041\"").string == "a\nb\"cA");
    CHECK(parse("\"\\u00e9\"").string == "\xc3\xa9");
    CHECK(dump(parse("{ \"b\" : [ 1 , 2 ], \"a\" : \"x\" }")) == "{\"a\":\"x\",\"b\":[1,2]}");
    CHECK(dump(parse("[true,false,null,\"q\\\"\"]")) == "[true,false,null,\"q\\\"\"]");
    CHECK(dump(parse("-12")) == "-12");
    CHECK(dump(parse("0.5")) == "0.5");

    CHECK(error_at("[1,]") == 3);
    CHECK(error_at("[1 2]") == 3);
    CHECK(error_at("") == 0);
    CHECK(error_at("{\"a\":1") == 6);
    CHECK(error_at("nul") == 3);
    CHECK(error_at("1 1") == 2);
    CHECK_DONE();
}
