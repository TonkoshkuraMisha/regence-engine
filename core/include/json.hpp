#pragma once
// Minimal strict JSON reader (RFC 8259) for protocol commands such as
// `set_personality json {...}`. Written for this project (MIT), no dependencies.
//
// Supports objects, arrays, strings (all escapes, \uXXXX with surrogate pairs,
// emitted as UTF-8), numbers, true/false/null. Rejects duplicate object keys,
// nesting deeper than MAX_DEPTH and trailing characters. Used only at command
// time, never inside the search.

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace regence::json {

struct Member;

struct Value {
    enum class Type : std::uint8_t { Null, Bool, Number, String, Array, Object };

    Type type = Type::Null;
    bool boolean = false;
    double number = 0.0;
    // Number written without fraction or exponent ("12", "-3").
    bool integral = false;
    // integral && the value fits in a signed 64-bit integer (then `integer` is exact).
    bool fits_int64 = false;
    std::int64_t integer = 0;
    std::string string;
    std::vector<Value> array;
    std::vector<Member> object;  // insertion order, keys unique

    // Member lookup on an object; nullptr when absent or not an object.
    [[nodiscard]] const Value* find(std::string_view key) const;
    [[nodiscard]] const char* type_name() const;
};

struct Member {
    std::string key;
    Value value;
};

struct ParseError {
    std::size_t offset = 0;  // byte offset of the offending character
    std::string message;

    [[nodiscard]] std::string describe() const {
        return "invalid JSON at offset " + std::to_string(offset) + ": " + message;
    }
};

inline constexpr int MAX_DEPTH = 32;

// Parses a complete JSON document. On failure returns std::nullopt and fills `error`.
[[nodiscard]] std::optional<Value> parse(std::string_view text, ParseError& error);

}  // namespace regence::json
