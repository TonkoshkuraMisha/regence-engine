#pragma once
// Typed writer for the single-line JSON of protocol replies (ARCHITECTURE.md §6). Commas, quotes and escapes are
// placed by the writer, never by string concatenation at the call site. Used only to format replies, never inside
// the search (it allocates).

#include <concepts>
#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

namespace regence {

// `s` with the JSON escapes for '"', '\\', control characters (\n, \r, \t, \u00XX); other bytes unchanged (UTF-8).
[[nodiscard]] std::string json_escape(std::string_view s);
// `v` with four decimals ("%.4f"), the protocol's format for complexity, temperature and probabilities.
[[nodiscard]] std::string fixed4_text(double v);

class JsonWriter {
public:
    JsonWriter& begin_object();
    JsonWriter& end_object();
    JsonWriter& begin_array();
    JsonWriter& end_array();

    // Member name inside an object; the next value call writes its value.
    JsonWriter& key(std::string_view name);

    JsonWriter& value(std::string_view s);
    JsonWriter& value(const char* s) { return value(std::string_view(s)); }
    JsonWriter& value(const std::string& s) { return value(std::string_view(s)); }
    JsonWriter& value(bool b);
    template <std::integral T>
        requires(!std::same_as<T, bool>)
    JsonWriter& value(T v) {
        return raw(std::to_string(v));
    }
    JsonWriter& null();
    // Fixed point with four decimals ("%.4f"): complexity, temperature and probabilities of the protocol.
    JsonWriter& fixed4(double v);
    // Shortest text that reads back to exactly `v` ("%.17g"): `bot_sample` weights and draws.
    JsonWriter& exact(double v);
    // An already serialized JSON value (an EvalTrace document).
    JsonWriter& raw(std::string_view json);

    // Shorthands for a member: key(name).value(v).
    template <typename T> JsonWriter& field(std::string_view name, const T& v) {
        key(name);
        return value(v);
    }

    [[nodiscard]] const std::string& str() const { return out_; }

private:
    void before_value();

    std::string out_;
    std::vector<bool> has_items_;  // per open container: an item was written, so the next one needs a comma
    bool after_key_ = false;
};

}  // namespace regence
