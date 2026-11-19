// Fuzz target: the strict JSON reader (core/src/json.cpp).
//
// Properties checked on every input, beyond "does not crash":
//   - a failure reports a byte offset inside the input (offset <= size) and a message;
//   - a success never nests more than json::MAX_DEPTH containers and never holds duplicate object keys;
//   - integral numbers that fit in int64 are exact (integer == number when |number| < 2^53).

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <string_view>
#include <unordered_set>

#include "json.hpp"

namespace {

[[noreturn]] void fail() { std::abort(); }

// `depth` counts the containers enclosing `v` (the reader allows at most MAX_DEPTH nested containers).
void check(const regence::json::Value& v, int depth) {
    using regence::json::Value;
    const bool container = v.type == Value::Type::Array || v.type == Value::Type::Object;
    if (container && depth + 1 > regence::json::MAX_DEPTH) fail();
    switch (v.type) {
        case Value::Type::Number:
            if (v.fits_int64 && !v.integral) fail();
            if (v.fits_int64 && std::fabs(v.number) < 9007199254740992.0 &&
                static_cast<double>(v.integer) != v.number)
                fail();
            break;
        case Value::Type::Array:
            for (const auto& item : v.array) check(item, depth + 1);
            break;
        case Value::Type::Object: {
            std::unordered_set<std::string_view> keys;
            for (const auto& m : v.object) {
                if (!keys.insert(m.key).second) fail();
                if (v.find(m.key) != &m.value) fail();
                check(m.value, depth + 1);
            }
            break;
        }
        default:
            break;
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    const std::string_view text(reinterpret_cast<const char*>(data), size);
    regence::json::ParseError error;
    const auto value = regence::json::parse(text, error);
    if (!value) {
        if (error.offset > size || error.message.empty()) fail();
        return 0;
    }
    check(*value, 0);
    return 0;
}
