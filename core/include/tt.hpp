#pragma once
// Zobrist-keyed transposition table, shared by all search threads (Lazy SMP).
//
// Each slot is two 64-bit words read and written with relaxed atomics: the packed entry data and
// `key ^ data`. A probe accepts a slot only when the two words still agree with the probed key, so an
// entry torn by a concurrent store is treated as a miss instead of returning mixed data.

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <memory>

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
        count_ = bytes / sizeof(Slot);
        slots_ = std::make_unique<Slot[]>(count_);
        clear();
    }

    void clear() {
        for (std::size_t i = 0; i < count_; ++i) {
            slots_[i].check.store(0, std::memory_order_relaxed);
            slots_[i].data.store(0, std::memory_order_relaxed);
        }
        generation_ = 0;
    }

    void new_search() { ++generation_; }

    [[nodiscard]] bool probe(std::uint64_t key, TTEntry& out) const {
        const TTEntry e = read(slots_[index(key)]);
        if (e.key == key && e.bound != BOUND_NONE) {
            out = e;
            return true;
        }
        return false;
    }

    void store(std::uint64_t key, int depth, int score, Bound bound, std::uint16_t move) {
        Slot& slot = slots_[index(key)];
        const TTEntry e = read(slot);
        // Replace when: empty slot, different position from an older search,
        // same position (keep its move if we have none), or deeper/exact data.
        const bool same = e.key == key;
        if (!same && e.bound != BOUND_NONE && e.generation == generation_ && e.depth > depth + 2 &&
            bound != BOUND_EXACT)
            return;
        if (same && move == 0) move = e.move;
        if (same && bound != BOUND_EXACT && e.depth > depth + 1 && e.generation == generation_) return;
        const std::uint64_t data = pack(static_cast<std::int16_t>(score), move, static_cast<std::int8_t>(depth), bound,
                                        generation_);
        slot.data.store(data, std::memory_order_relaxed);
        slot.check.store(key ^ data, std::memory_order_relaxed);
    }

    // Permille of the first 1000 slots filled during the current search.
    [[nodiscard]] int hashfull() const {
        int used = 0;
        const std::size_t n = std::min<std::size_t>(1000, count_);
        for (std::size_t i = 0; i < n; ++i) {
            const TTEntry e = read(slots_[i]);
            if (e.bound != BOUND_NONE && e.generation == generation_) ++used;
        }
        return static_cast<int>(used * std::size_t{1000} / n);
    }

   private:
    struct Slot {
        std::atomic<std::uint64_t> check{0};  // key ^ data
        std::atomic<std::uint64_t> data{0};
    };
    static_assert(sizeof(Slot) == 16, "two 64-bit words per slot");

    // data: score (bits 0-15), move (16-31), depth (32-39), bound (40-47), generation (48-55).
    [[nodiscard]] static std::uint64_t pack(std::int16_t score, std::uint16_t move, std::int8_t depth, Bound bound,
                                            std::uint8_t generation) {
        return static_cast<std::uint64_t>(static_cast<std::uint16_t>(score)) |
               static_cast<std::uint64_t>(move) << 16 |
               static_cast<std::uint64_t>(static_cast<std::uint8_t>(depth)) << 32 |
               static_cast<std::uint64_t>(bound) << 40 | static_cast<std::uint64_t>(generation) << 48;
    }

    [[nodiscard]] static TTEntry read(const Slot& slot) {
        const std::uint64_t data = slot.data.load(std::memory_order_relaxed);
        const std::uint64_t check = slot.check.load(std::memory_order_relaxed);
        TTEntry e;
        e.key = check ^ data;
        e.score = static_cast<std::int16_t>(static_cast<std::uint16_t>(data & 0xFFFF));
        e.move = static_cast<std::uint16_t>(data >> 16 & 0xFFFF);
        e.depth = static_cast<std::int8_t>(static_cast<std::uint8_t>(data >> 32 & 0xFF));
        e.bound = static_cast<std::uint8_t>(data >> 40 & 0xFF);
        e.generation = static_cast<std::uint8_t>(data >> 48 & 0xFF);
        return e;
    }

    [[nodiscard]] std::size_t index(std::uint64_t key) const {
#if defined(_MSC_VER) && !defined(__clang__)
        return static_cast<std::size_t>(__umulh(key, static_cast<std::uint64_t>(count_)));
#else
        __extension__ using u128 = unsigned __int128;  // GCC/Clang extension, silenced under -Wpedantic
        return static_cast<std::size_t>((static_cast<u128>(key) * count_) >> 64);
#endif
    }

    std::unique_ptr<Slot[]> slots_;
    std::size_t count_ = 0;
    std::uint8_t generation_ = 0;
};

}  // namespace regence
