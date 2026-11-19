#pragma once
// Zobrist-keyed transposition table (single-threaded search).

#include <algorithm>
#include <cstdint>
#include <vector>

#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
#endif

namespace regence {

enum Bound : std::uint8_t { BOUND_NONE = 0, BOUND_UPPER = 1, BOUND_LOWER = 2, BOUND_EXACT = 3 };

struct TTEntry {
    std::uint64_t key = 0;
    std::int16_t score = 0;
    std::uint16_t move = 0;
    std::int8_t depth = 0;
    std::uint8_t bound = BOUND_NONE;
    std::uint8_t generation = 0;
};

class TranspositionTable {
   public:
    explicit TranspositionTable(std::size_t mb = 16) { resize(mb); }

    void resize(std::size_t mb) {
        const std::size_t bytes = std::max<std::size_t>(mb, 1) * 1024 * 1024;
        std::size_t count = bytes / sizeof(TTEntry);
        table_.assign(count, TTEntry{});
        generation_ = 0;
    }

    void clear() {
        std::fill(table_.begin(), table_.end(), TTEntry{});
        generation_ = 0;
    }

    void new_search() { ++generation_; }

    [[nodiscard]] bool probe(std::uint64_t key, TTEntry& out) const {
        const TTEntry& e = table_[index(key)];
        if (e.key == key && e.bound != BOUND_NONE) {
            out = e;
            return true;
        }
        return false;
    }

    void store(std::uint64_t key, int depth, int score, Bound bound, std::uint16_t move) {
        TTEntry& e = table_[index(key)];
        // Replace when: empty slot, different position from an older search,
        // same position (keep its move if we have none), or deeper/exact data.
        const bool same = e.key == key;
        if (!same && e.bound != BOUND_NONE && e.generation == generation_ && e.depth > depth + 2 &&
            bound != BOUND_EXACT)
            return;
        if (same && move == 0) move = e.move;
        if (same && bound != BOUND_EXACT && e.depth > depth + 1 && e.generation == generation_) return;
        e.key = key;
        e.score = static_cast<std::int16_t>(score);
        e.move = move;
        e.depth = static_cast<std::int8_t>(depth);
        e.bound = bound;
        e.generation = generation_;
    }

    // Permille of the first 1000 slots filled during the current search.
    [[nodiscard]] int hashfull() const {
        int used = 0;
        const std::size_t n = std::min<std::size_t>(1000, table_.size());
        for (std::size_t i = 0; i < n; ++i)
            if (table_[i].bound != BOUND_NONE && table_[i].generation == generation_) ++used;
        return static_cast<int>(used * std::size_t{1000} / n);
    }

   private:
    [[nodiscard]] std::size_t index(std::uint64_t key) const {
#if defined(_MSC_VER) && !defined(__clang__)
        return static_cast<std::size_t>(__umulh(key, static_cast<std::uint64_t>(table_.size())));
#else
        __extension__ using u128 = unsigned __int128;  // GCC/Clang extension, silenced under -Wpedantic
        return static_cast<std::size_t>((static_cast<u128>(key) * table_.size()) >> 64);
#endif
    }

    std::vector<TTEntry> table_;
    std::uint8_t generation_ = 0;
};

}  // namespace regence
