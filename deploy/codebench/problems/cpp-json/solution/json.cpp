#include "json.hpp"

#include <cmath>
#include <cstdio>
#include <cstdlib>

ParseError::ParseError(const std::string& what, std::size_t at)
    : std::runtime_error(what + " at offset " + std::to_string(at)), offset(at) {}

namespace {

constexpr int kMaxDepth = 256;

bool is_digit(char c) { return c >= '0' && c <= '9'; }

struct Parser {
    const std::string& s;
    std::size_t i = 0;
    int depth = 0;

    explicit Parser(const std::string& text) : s(text) {}

    [[noreturn]] void fail(const std::string& what, std::size_t at) const { throw ParseError(what, at); }
    bool eof() const { return i >= s.size(); }
    void need() const {
        if (eof()) fail("unexpected end of input", i);
    }
    void ws() {
        while (!eof() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\n' || s[i] == '\r')) ++i;
    }

    Value value() {
        ws();
        need();
        char c = s[i];
        if (c == '{') return object();
        if (c == '[') return array();
        if (c == '"') {
            Value v;
            v.kind = Value::Kind::String;
            v.string = string();
            return v;
        }
        if (c == '-' || is_digit(c)) return number();
        Value v;
        if (c == 't') {
            literal("true");
            v.kind = Value::Kind::Bool;
            v.boolean = true;
        } else if (c == 'f') {
            literal("false");
            v.kind = Value::Kind::Bool;
        } else if (c == 'n') {
            literal("null");
        } else {
            fail("unexpected character", i);
        }
        return v;
    }

    void literal(const char* word) {
        for (const char* w = word; *w; ++w, ++i) {
            need();
            if (s[i] != *w) fail("unexpected character", i);
        }
    }

    void digits() {
        need();
        if (!is_digit(s[i])) fail("expected a digit", i);
        while (!eof() && is_digit(s[i])) ++i;
    }

    Value number() {
        std::size_t start = i;
        if (s[i] == '-') ++i;
        need();
        if (s[i] == '0') {
            ++i;
        } else {
            digits();
        }
        if (!eof() && s[i] == '.') {
            ++i;
            digits();
        }
        if (!eof() && (s[i] == 'e' || s[i] == 'E')) {
            ++i;
            if (!eof() && (s[i] == '+' || s[i] == '-')) ++i;
            digits();
        }
        Value v;
        v.kind = Value::Kind::Number;
        v.number = std::strtod(s.substr(start, i - start).c_str(), nullptr);
        if (std::isinf(v.number)) fail("number out of range", start);
        return v;
    }

    unsigned hex4() {
        unsigned v = 0;
        for (int k = 0; k < 4; ++k, ++i) {
            need();
            char c = s[i];
            unsigned d;
            if (c >= '0' && c <= '9') d = c - '0';
            else if (c >= 'a' && c <= 'f') d = c - 'a' + 10;
            else if (c >= 'A' && c <= 'F') d = c - 'A' + 10;
            else fail("bad \\u escape", i);
            v = v * 16 + d;
        }
        return v;
    }

    static void put_utf8(std::string& out, unsigned cp) {
        if (cp < 0x80) {
            out += static_cast<char>(cp);
        } else if (cp < 0x800) {
            out += static_cast<char>(0xC0 | (cp >> 6));
            out += static_cast<char>(0x80 | (cp & 0x3F));
        } else if (cp < 0x10000) {
            out += static_cast<char>(0xE0 | (cp >> 12));
            out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
            out += static_cast<char>(0x80 | (cp & 0x3F));
        } else {
            out += static_cast<char>(0xF0 | (cp >> 18));
            out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
            out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
            out += static_cast<char>(0x80 | (cp & 0x3F));
        }
    }

    // The length of the well-formed UTF-8 sequence starting at `at`.
    std::size_t utf8_length(std::size_t at) const {
        auto byte = [&](std::size_t k) -> int {
            return at + k < s.size() ? static_cast<unsigned char>(s[at + k]) : -1;
        };
        auto in = [](int x, int lo, int hi) { return x >= lo && x <= hi; };
        int lead = byte(0), lo = 0x80, hi = 0xBF;
        std::size_t n;
        if (in(lead, 0xC2, 0xDF)) n = 2;
        else if (lead == 0xE0) n = 3, lo = 0xA0;
        else if (in(lead, 0xE1, 0xEC) || in(lead, 0xEE, 0xEF)) n = 3;
        else if (lead == 0xED) n = 3, hi = 0x9F;
        else if (lead == 0xF0) n = 4, lo = 0x90;
        else if (in(lead, 0xF1, 0xF3)) n = 4;
        else if (lead == 0xF4) n = 4, hi = 0x8F;
        else fail("ill-formed UTF-8", at);
        if (!in(byte(1), lo, hi)) fail("ill-formed UTF-8", at);
        for (std::size_t k = 2; k < n; ++k)
            if (!in(byte(k), 0x80, 0xBF)) fail("ill-formed UTF-8", at);
        return n;
    }

    std::string string() {
        ++i;  // the opening quote
        std::string out;
        for (;;) {
            need();
            unsigned char c = static_cast<unsigned char>(s[i]);
            if (c == '"') {
                ++i;
                return out;
            }
            if (c < 0x20) fail("control character in a string", i);
            if (c == '\\') {
                std::size_t backslash = i++;
                need();
                char e = s[i++];
                switch (e) {
                    case '"': out += '"'; break;
                    case '\\': out += '\\'; break;
                    case '/': out += '/'; break;
                    case 'b': out += '\b'; break;
                    case 'f': out += '\f'; break;
                    case 'n': out += '\n'; break;
                    case 'r': out += '\r'; break;
                    case 't': out += '\t'; break;
                    case 'u': {
                        unsigned cp = hex4();
                        if (cp >= 0xDC00 && cp <= 0xDFFF) fail("lone low surrogate", backslash);
                        if (cp >= 0xD800 && cp <= 0xDBFF) {
                            if (i + 1 >= s.size() || s[i] != '\\' || s[i + 1] != 'u')
                                fail("lone high surrogate", backslash);
                            i += 2;
                            unsigned low = hex4();
                            if (low < 0xDC00 || low > 0xDFFF) fail("lone high surrogate", backslash);
                            cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                        }
                        put_utf8(out, cp);
                        break;
                    }
                    default:
                        fail("bad escape", i - 1);
                }
                continue;
            }
            if (c < 0x80) {
                out += static_cast<char>(c);
                ++i;
                continue;
            }
            std::size_t n = utf8_length(i);
            out.append(s, i, n);
            i += n;
        }
    }

    void enter() {
        if (++depth > kMaxDepth) fail("nested too deep", i);
        ++i;
    }

    Value array() {
        enter();
        Value v;
        v.kind = Value::Kind::Array;
        ws();
        need();
        if (s[i] == ']') {
            ++i;
            --depth;
            return v;
        }
        for (;;) {
            v.array.push_back(value());
            ws();
            need();
            if (s[i] == ',') {
                ++i;
            } else if (s[i] == ']') {
                ++i;
                --depth;
                return v;
            } else {
                fail("expected , or ]", i);
            }
        }
    }

    Value object() {
        enter();
        Value v;
        v.kind = Value::Kind::Object;
        ws();
        need();
        if (s[i] == '}') {
            ++i;
            --depth;
            return v;
        }
        for (;;) {
            ws();
            need();
            if (s[i] != '"') fail("expected a key", i);
            std::size_t key_at = i;
            std::string key = string();
            if (v.object.count(key)) fail("duplicate key", key_at);
            ws();
            need();
            if (s[i] != ':') fail("expected :", i);
            ++i;
            v.object.emplace(std::move(key), value());
            ws();
            need();
            if (s[i] == ',') {
                ++i;
            } else if (s[i] == '}') {
                ++i;
                --depth;
                return v;
            } else {
                fail("expected , or }", i);
            }
        }
    }
};

void write_string(std::string& out, const std::string& s) {
    out += '"';
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof buf, "\\u%04x", c);
                    out += buf;
                } else {
                    out += static_cast<char>(c);
                }
        }
    }
    out += '"';
}

void write(std::string& out, const Value& v) {
    switch (v.kind) {
        case Value::Kind::Null: out += "null"; break;
        case Value::Kind::Bool: out += v.boolean ? "true" : "false"; break;
        case Value::Kind::Number: {
            double d = v.number;
            if (!std::isfinite(d)) throw std::domain_error("JSON has no NaN or infinity");
            char buf[40];
            if (d == std::floor(d) && std::fabs(d) < 1e15) {
                if (d == 0) d = 0.0;
                std::snprintf(buf, sizeof buf, "%.0f", d);
            } else {
                std::snprintf(buf, sizeof buf, "%.17g", d);
            }
            out += buf;
            break;
        }
        case Value::Kind::String: write_string(out, v.string); break;
        case Value::Kind::Array: {
            out += '[';
            bool first = true;
            for (const Value& item : v.array) {
                if (!first) out += ',';
                first = false;
                write(out, item);
            }
            out += ']';
            break;
        }
        case Value::Kind::Object: {
            out += '{';
            bool first = true;
            for (const auto& kv : v.object) {
                if (!first) out += ',';
                first = false;
                write_string(out, kv.first);
                out += ':';
                write(out, kv.second);
            }
            out += '}';
            break;
        }
    }
}

}  // namespace

Value parse(const std::string& text) {
    Parser p(text);
    Value v = p.value();
    p.ws();
    if (!p.eof()) p.fail("unexpected character after the value", p.i);
    return v;
}

std::string dump(const Value& value) {
    std::string out;
    write(out, value);
    return out;
}
