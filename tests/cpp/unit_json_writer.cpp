// JsonWriter (json_writer.hpp): separators, nesting, escapes and number formats of the protocol replies.

#include <doctest.h>

#include <cstdint>
#include <limits>
#include <string>

#include "json_writer.hpp"

using regence::json_escape;
using regence::JsonWriter;

TEST_CASE("objects and arrays get commas between items only") {
    JsonWriter w;
    w.begin_object().field("a", 1).field("b", "x").key("c").begin_array().value(1).value(2).end_array();
    w.key("d").begin_object().end_object().key("e").begin_array().end_array().end_object();
    CHECK(w.str() == R"({"a":1,"b":"x","c":[1,2],"d":{},"e":[]})");
}

TEST_CASE("arrays of objects and nested arrays") {
    JsonWriter w;
    w.begin_array();
    w.begin_object().field("u", true).end_object();
    w.begin_object().field("u", false).key("n").null().end_object();
    w.begin_array().value(3).end_array();
    w.end_array();
    CHECK(w.str() == R"([{"u":true},{"u":false,"n":null},[3]])");
}

TEST_CASE("integers of every width are written exactly") {
    JsonWriter w;
    w.begin_array()
        .value(std::numeric_limits<std::int64_t>::min())
        .value(std::numeric_limits<std::uint64_t>::max())
        .value(static_cast<unsigned>(7))
        .value(std::size_t{0})
        .end_array();
    CHECK(w.str() == "[-9223372036854775808,18446744073709551615,7,0]");
}

TEST_CASE("bool overload wins over the integer template") {
    JsonWriter w;
    w.begin_array().value(true).value(1).end_array();
    CHECK(w.str() == "[true,1]");
}

TEST_CASE("fixed4 and exact number formats") {
    JsonWriter w;
    w.begin_array().fixed4(0.5).fixed4(-0.00004).fixed4(1.0 / 3.0).exact(0.1).exact(1.0).end_array();
    CHECK(w.str() == "[0.5000,-0.0000,0.3333,0.10000000000000001,1]");
    CHECK(regence::fixed4_text(2.25) == "2.2500");
}

TEST_CASE("raw values are embedded unchanged and counted as items") {
    JsonWriter w;
    w.begin_object().key("t").raw(R"({"x":[1]})").field("n", 2).end_object();
    CHECK(w.str() == R"({"t":{"x":[1]},"n":2})");
}

TEST_CASE("strings and keys are escaped") {
    CHECK(json_escape("plain") == "plain");
    // Expected values as raw strings: what the JSON text contains, character for character.
    CHECK(json_escape(R"(a"b\c)") == R"(a\"b\\c)");
    CHECK(json_escape(std::string{'\n', '\r', '\t'}) == R"(\n\r\t)");
    CHECK(json_escape(std::string{'\x01', '\x1f'}) == R"(\u0001\u001f)");
    CHECK(json_escape("\xd0\x96") == "\xd0\x96");  // UTF-8 passes through
    JsonWriter w;
    w.begin_object().field(R"(k")", std::string{'v', '\n'}).end_object();
    CHECK(w.str() == R"({"k\"":"v\n"})");
}
