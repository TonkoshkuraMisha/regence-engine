// Fuzz target: the opening book reader (core/src/book.cpp, ARCHITECTURE.md §5.6).
//
// Properties checked on every input, beyond "does not crash":
//   - a rejected file leaves the book empty and gives a reason;
//   - an accepted file has 1..16 strictly increasing band bounds and exactly (size - header) / 16 entries;
//   - every book move returned for the start position is legal there, has a count >= 1 and the list is sorted by
//     count, for every band and for ratings around every bound.

#include <algorithm>
#include <climits>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <string>
#include <string_view>

#include <chess.hpp>

#include "book.hpp"

namespace {

[[noreturn]] void fail() { std::abort(); }

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    const std::string_view bytes(reinterpret_cast<const char*>(data), size);
    regence::Book book;
    std::string error;
    if (!book.parse(bytes, error)) {
        if (book.loaded() || book.entries() != 0 || error.empty()) fail();
        return 0;
    }
    const auto& bounds = book.bounds();
    if (bounds.empty() || bounds.size() > regence::Book::MAX_BANDS) fail();
    for (std::size_t i = 1; i < bounds.size(); ++i)
        if (bounds[i] <= bounds[i - 1]) fail();
    const std::size_t head = 12 + 4 * bounds.size() + 12;
    if (size < head || (size - head) % 16 != 0 || (size - head) / 16 != book.entries()) fail();

    const chess::Board board(chess::constants::STARTPOS);
    chess::Movelist legal;
    chess::movegen::legalmoves(legal, board);
    for (std::size_t band = 0; band < bounds.size(); ++band) {
        for (const int delta : {-1, 0, 1}) {
            const long long wide = static_cast<long long>(bounds[band]) + delta;  // bounds may be INT_MIN/INT_MAX
            const int elo = static_cast<int>(std::clamp<long long>(wide, INT_MIN, INT_MAX));
            const int b = book.band_of(elo);
            if (b < 0 || static_cast<std::size_t>(b) >= bounds.size()) fail();
        }
        const auto moves = book.moves(board, static_cast<int>(band));
        for (std::size_t i = 0; i < moves.size(); ++i) {
            if (moves[i].count == 0) fail();
            if (i > 0 && moves[i].count > moves[i - 1].count) fail();
            bool found = false;
            for (const chess::Move& m : legal) found = found || m == moves[i].move;
            if (!found) fail();
        }
    }
    return 0;
}
