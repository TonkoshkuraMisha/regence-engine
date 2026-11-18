#include "json.hpp"

#include <charconv>
#include <cstdlib>

namespace regence::json {

const Value* Value::find(std::string_view key) const {
    if (type != Type::Object) return nullptr;
    for (const Member& m : object)
        if (m.key == key) return &m.value;
    return nullptr;
}

const char* Value::type_name() const {
    switch (type) {
        case Type::Null:
            return "null";
        case Type::Bool:
            return "boolean";
        case Type::Number:
            return "number";
        case Type::String:
            return "string";
        case Type::Array:
            return "array";
        case Type::Object:
            return "object";
    }
    return "unknown";
}

namespace {

class Parser {
   public:
    Parser(std::string_view text, ParseError& error) : s_(text), err_(error) {}

    std::optional<Value> document() {
        Value v;
        skip_ws();
        if (!value(v, 0)) return std::nullopt;
        skip_ws();
        if (pos_ != s_.size()) return fail("unexpected trailing characters");
        return v;
    }

   private:
    std::string_view s_;
    ParseError& err_;
    std::size_t pos_ = 0;

    std::nullopt_t fail(std::string message) {
        err_.offset = pos_;
        err_.message = std::move(message);
        return std::nullopt;
    }

    bool error(std::string message) {
        fail(std::move(message));
        return false;
    }

    [[nodiscard]] bool at_end() const { return pos_ >= s_.size(); }
    [[nodiscard]] char peek() const { return s_[pos_]; }

    void skip_ws() {
        while (!at_end() && (peek() == ' ' || peek() == '\t' || peek() == '\n' || peek() == '\r')) ++pos_;
    }

    bool literal(std::string_view word) {
        if (s_.substr(pos_, word.size()) != word) return error("invalid literal");
        pos_ += word.size();
        return true;
    }

    bool value(Value& out, int depth) {
        if (at_end()) return error("unexpected end of input");
        switch (peek()) {
            case '{':
                return object(out, depth + 1);
            case '[':
                return array(out, depth + 1);
            case '"':
                out.type = Value::Type::String;
                return string(out.string);
            case 't':
                out.type = Value::Type::Bool;
                out.boolean = true;
                return literal("true");
            case 'f':
                out.type = Value::Type::Bool;
                out.boolean = false;
                return literal("false");
            case 'n':
                out.type = Value::Type::Null;
                return literal("null");
            default:
                if (peek() == '-' || (peek() >= '0' && peek() <= '9')) return number(out);
                return error(std::string("unexpected character '") + peek() + "'");
        }
    }

    bool object(Value& out, int depth) {
        if (depth > MAX_DEPTH) return error("nesting deeper than " + std::to_string(MAX_DEPTH));
        out.type = Value::Type::Object;
        ++pos_;  // '{'
        skip_ws();
        if (!at_end() && peek() == '}') {
            ++pos_;
            return true;
        }
        while (true) {
            skip_ws();
            if (at_end() || peek() != '"') return error("expected a string key");
            const std::size_t key_pos = pos_;
            std::string key;
            if (!string(key)) return false;
            if (out.find(key) != nullptr) {
                pos_ = key_pos;
                return error("duplicate key '" + key + "'");
            }
            skip_ws();
            if (at_end() || peek() != ':') return error("expected ':'");
            ++pos_;
            skip_ws();
            Member m;
            m.key = std::move(key);
            if (!value(m.value, depth)) return false;
            out.object.push_back(std::move(m));
            skip_ws();
            if (at_end()) return error("unexpected end of input, expected ',' or '}'");
            if (peek() == ',') {
                ++pos_;
                continue;
            }
            if (peek() == '}') {
                ++pos_;
                return true;
            }
            return error("expected ',' or '}'");
        }
    }

    bool array(Value& out, int depth) {
        if (depth > MAX_DEPTH) return error("nesting deeper than " + std::to_string(MAX_DEPTH));
        out.type = Value::Type::Array;
        ++pos_;  // '['
        skip_ws();
        if (!at_end() && peek() == ']') {
            ++pos_;
            return true;
        }
        while (true) {
            skip_ws();
            Value v;
            if (!value(v, depth)) return false;
            out.array.push_back(std::move(v));
            skip_ws();
            if (at_end()) return error("unexpected end of input, expected ',' or ']'");
            if (peek() == ',') {
                ++pos_;
                continue;
            }
            if (peek() == ']') {
                ++pos_;
                return true;
            }
            return error("expected ',' or ']'");
        }
    }

    bool hex4(std::uint32_t& cp) {
        if (pos_ + 4 > s_.size()) return error("truncated \\u escape");
        cp = 0;
        for (int i = 0; i < 4; ++i) {
            const char c = s_[pos_ + static_cast<std::size_t>(i)];
            cp <<= 4;
            if (c >= '0' && c <= '9')
                cp |= static_cast<std::uint32_t>(c - '0');
            else if (c >= 'a' && c <= 'f')
                cp |= static_cast<std::uint32_t>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F')
                cp |= static_cast<std::uint32_t>(c - 'A' + 10);
            else
                return error("invalid hex digit in \\u escape");
        }
        pos_ += 4;
        return true;
    }

    static void append_utf8(std::string& out, std::uint32_t cp) {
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

    bool string(std::string& out) {
        ++pos_;  // opening quote
        while (true) {
            if (at_end()) return error("unterminated string");
            const char c = peek();
            if (c == '"') {
                ++pos_;
                return true;
            }
            if (static_cast<unsigned char>(c) < 0x20) return error("control character in string");
            if (c != '\\') {
                out += c;
                ++pos_;
                continue;
            }
            ++pos_;  // backslash
            if (at_end()) return error("unterminated escape");
            const char e = peek();
            ++pos_;
            switch (e) {
                case '"':
                    out += '"';
                    break;
                case '\\':
                    out += '\\';
                    break;
                case '/':
                    out += '/';
                    break;
                case 'b':
                    out += '\b';
                    break;
                case 'f':
                    out += '\f';
                    break;
                case 'n':
                    out += '\n';
                    break;
                case 'r':
                    out += '\r';
                    break;
                case 't':
                    out += '\t';
                    break;
                case 'u': {
                    std::uint32_t cp = 0;
                    if (!hex4(cp)) return false;
                    if (cp >= 0xDC00 && cp <= 0xDFFF) return error("unpaired low surrogate");
                    if (cp >= 0xD800 && cp <= 0xDBFF) {
                        if (s_.substr(pos_, 2) != "\\u") return error("unpaired high surrogate");
                        pos_ += 2;
                        std::uint32_t low = 0;
                        if (!hex4(low)) return false;
                        if (low < 0xDC00 || low > 0xDFFF) return error("invalid low surrogate");
                        cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                    }
                    append_utf8(out, cp);
                    break;
                }
                default:
                    --pos_;
                    return error(std::string("invalid escape '\\") + e + "'");
            }
        }
    }

    bool digits() {
        if (at_end() || peek() < '0' || peek() > '9') return error("expected a digit");
        while (!at_end() && peek() >= '0' && peek() <= '9') ++pos_;
        return true;
    }

    bool number(Value& out) {
        const std::size_t start = pos_;
        out.type = Value::Type::Number;
        out.integral = true;
        if (peek() == '-') ++pos_;
        if (at_end()) return error("expected a digit");
        if (peek() == '0') {
            ++pos_;
            if (!at_end() && peek() >= '0' && peek() <= '9') return error("leading zeros are not allowed");
        } else if (!digits()) {
            return false;
        }
        if (!at_end() && peek() == '.') {
            ++pos_;
            out.integral = false;
            if (!digits()) return false;
        }
        if (!at_end() && (peek() == 'e' || peek() == 'E')) {
            ++pos_;
            out.integral = false;
            if (!at_end() && (peek() == '+' || peek() == '-')) ++pos_;
            if (!digits()) return false;
        }
        const std::string text(s_.substr(start, pos_ - start));
        out.number = std::strtod(text.c_str(), nullptr);
        if (out.integral) {
            const auto [ptr, ec] = std::from_chars(text.data(), text.data() + text.size(), out.integer);
            out.fits_int64 = ec == std::errc() && ptr == text.data() + text.size();
        }
        return true;
    }
};

}  // namespace

std::optional<Value> parse(std::string_view text, ParseError& error) {
    Parser p(text, error);
    return p.document();
}

}  // namespace regence::json
