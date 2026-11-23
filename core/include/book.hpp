#pragma once
// Human opening book per rating band (ARCHITECTURE.md §5.6), built by tools/book.py.

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

#include <chess.hpp>

namespace regence {

struct BookMove {
    chess::Move move;
    std::uint16_t code = 0;
    std::uint32_t count = 0;
};

class Book {
   public:
    static constexpr std::size_t MAX_BANDS = 16;

    // Reads and validates a book file. On failure the book is left empty and `error` says why.
    bool load(const std::string& path, std::string& error);
    // Validates and adopts the bytes of a book file (the body of `load`; also used by tests and fuzzing).
    bool parse(std::string_view bytes, std::string& error);
    void clear();

    [[nodiscard]] bool loaded() const { return !bounds_.empty(); }
    [[nodiscard]] std::size_t entries() const { return entries_.size(); }
    [[nodiscard]] const std::vector<std::int32_t>& bounds() const { return bounds_; }
    // Band of a rating: the last band whose lower bound is at most `elo`; band 0 below every bound.
    [[nodiscard]] int band_of(int elo) const;
    // Legal book moves of `board` in `band`, most frequent first (ties: move code order).
    [[nodiscard]] std::vector<BookMove> moves(const chess::Board& board, int band) const;

   private:
    struct Entry {
        std::uint64_t key;
        std::uint16_t code;
        std::uint8_t band;
        std::uint32_t count;
    };
    std::vector<std::int32_t> bounds_;
    std::vector<Entry> entries_;
};

// FNV-1a 64 of a byte string.
[[nodiscard]] std::uint64_t fnv1a64(std::string_view bytes);
// Book key of a position: FNV-1a 64 of the first four fields of its FEN.
[[nodiscard]] std::uint64_t book_key(const chess::Board& board);
// UCI text of a move code (from | to << 6 | promotion << 12), or "" when the code is invalid.
[[nodiscard]] std::string book_code_uci(std::uint16_t code);

}  // namespace regence
