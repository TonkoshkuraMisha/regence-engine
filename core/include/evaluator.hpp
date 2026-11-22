#pragma once
// Hand-Crafted Evaluation (HCE) with tapered terms, full tracing, and
// personality multipliers.

#include <chess.hpp>

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

#include "eval_params.hpp"
#include "eval_trace.hpp"
#include "personality.hpp"

namespace regence {

// Cache of the pawn-structure term, which depends only on the two pawn bitboards. Each entry stores both
// bitboards and is used only on an exact match, so a hit returns exactly what the evaluator would compute
// (no hash collisions). The value is the raw, unweighted score per colour, so it is independent of the
// personality. One cache per searching thread; allocated once, never during search.
class PawnCache {
   public:
    static constexpr std::size_t ENTRIES = std::size_t{1} << 14;  // 32 bytes each: 512 KiB

    struct Entry {
        // Impossible pawn sets (pawns on every square) mark empty slots.
        std::uint64_t white = ~std::uint64_t{0};
        std::uint64_t black = ~std::uint64_t{0};
        std::array<Score, 2> score{};
    };

    PawnCache() : entries_(ENTRIES) {}

    [[nodiscard]] Entry& slot(std::uint64_t white, std::uint64_t black) {
        // Multiplicative mixing of both sets; the top bits index the table.
        const std::uint64_t h = white * 0x9E3779B97F4A7C15ULL ^ black * 0xC2B2AE3D27D4EB4FULL;
        return entries_[static_cast<std::size_t>(h >> (64 - 14))];
    }
    void clear() { std::fill(entries_.begin(), entries_.end(), Entry{}); }

   private:
    std::vector<Entry> entries_;
};

class Evaluator {
   public:
    // Evaluates `board` from the side-to-move's perspective (centipawns).
    // `engine` is the colour the personality plays: aggression/caution are
    // applied asymmetrically relative to it. When `out` is non-null the full
    // breakdown is written into it.
    static int evaluate(const chess::Board& board, const Personality& pers, chess::Color engine,
                        EvalTrace* out = nullptr);

    // The same value as `evaluate` without a trace, reading and filling `pawns` for the pawn-structure term
    // (the search path).
    static int evaluate(const chess::Board& board, const Personality& pers, chess::Color engine,
                        PawnCache& pawns);

    // Objective (neutral personality) breakdown of a position.
    static EvalTrace trace(const chess::Board& board);

    // Centipawn piece values used by SEE / MVV-LVA (king = very large).
    static int see_value(chess::PieceType pt);

    // Game phase in [0, MAX_PHASE]; MAX_PHASE == full middlegame material.
    static int phase(const chess::Board& board);

    // Tunable parameters (ARCHITECTURE.md §10.2). set_params is called only while no search runs.
    static const EvalParams& params();
    static const EvalParams& default_params();
    static void set_params(const EvalParams& p);

    // Neutral White-POV evaluation of `board` (EvalTrace::total) with the coefficient of every parameter.
    static int coefficients(const chess::Board& board, EvalCoeffs& out);

   private:
    static int evaluate_impl(const chess::Board& board, const Personality& pers, chess::Color engine,
                             EvalTrace* out, PawnCache* pawns, EvalCoeffs* co);
};

}  // namespace regence
