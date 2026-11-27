#pragma once
// Parsing of protocol input (ARCHITECTURE.md §6.1): tokens, integers, moves in UCI and SAN, FEN validation,
// SearchFeatures values and search limits. Pure functions of their arguments, used by the command handlers and
// tested directly by the C++ unit tests. Command time only, never inside the search.

#include <charconv>
#include <cstddef>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <chess.hpp>

#include "search.hpp"

namespace regence {

// Whitespace-separated tokens of a command line.
[[nodiscard]] std::vector<std::string> split(const std::string& line);
// ASCII lower case.
[[nodiscard]] std::string lower(std::string s);

// Whole-string base-10 integer with an optional sign; false on junk or 64-bit overflow. std::from_chars instead of
// std::stoll: no exceptions, no locale, and no strtoll call (glibc >= 2.38 headers redirect it to __isoc23_strtoll,
// raising the minimum glibc of Linux builds). A leading '+' is accepted, as std::stoll did.
[[nodiscard]] bool parse_int(const std::string& s, long long& out);

// Whole-string number of type T (std::from_chars rules: no sign for unsigned types, no '+').
template <typename T> [[nodiscard]] bool parse_number(const std::string& s, T& out) {
    const char* end = s.data() + s.size();
    const auto [ptr, ec] = std::from_chars(s.data(), end, out);
    return ec == std::errc() && ptr == end;
}

// A move in UCI coordinate notation ("e2e4", "a7a8q"), or Move::NO_MOVE when `text` is not one. The format is
// checked before chess-library sees it: its Square parser does not reject letters outside a-h / digits outside 1-8
// ("weighted" became an out-of-range square; found by fuzzing). The move is not checked for legality.
[[nodiscard]] chess::Move parse_uci_move(const chess::Board& board, const std::string& text);
// `text` as a legal move in UCI notation, or Move::NO_MOVE.
[[nodiscard]] chess::Move legal_uci_move(const chess::Board& board, const std::string& text);
// SAN without what does not identify the move: check marks, annotation glyphs, "e.p.", the '=' of a promotion and
// the zero-for-O castling spelling ("0-0" -> "O-O").
[[nodiscard]] std::string san_key(std::string_view san);
// `text` in SAN, matched against the SAN of every legal move (no SAN parser sees the input). The generated SAN is
// minimally disambiguated, so at most one move matches; an under-disambiguated "Nd2" matches none.
[[nodiscard]] chess::Move legal_san_move(const chess::Board& board, const std::string& text);

// FEN checks that chess-library does not make (each one found by fuzzing; details in uci_parse.cpp).
[[nodiscard]] bool standard_castling_field(const std::string& fen);
[[nodiscard]] bool fen_placement_well_formed(const std::string& fen);
[[nodiscard]] bool castling_field_charset(const std::string& fen);
[[nodiscard]] bool position_legal(const chess::Board& b);
[[nodiscard]] bool en_passant_consistent(const chess::Board& b);
[[nodiscard]] bool castling_rights_consistent(const chess::Board& b, bool chess960);

// Applies a SearchFeatures value ("all,-nmp,+se", ...) to `f`; false with `err` on the first bad token (`f` is then
// unchanged). ARCHITECTURE.md §4, "Feature switches".
[[nodiscard]] bool parse_search_features(const std::string& value, SearchFeatures& f, std::string& err);
// The switches that are on, space-separated, or "none".
[[nodiscard]] std::string search_features_text(const SearchFeatures& f);

// `go` keywords that take an integer argument.
[[nodiscard]] bool is_numeric_go_key(const std::string& k);
// Parses "depth N", "movetime MS", "nodes N", "multipv K" and the flag "traces" from t[start...].
[[nodiscard]] bool parse_limits(const std::vector<std::string>& t, std::size_t start, SearchLimits& lim, bool& traces,
                                std::string& err);

}  // namespace regence
