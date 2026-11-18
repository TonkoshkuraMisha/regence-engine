#pragma once
// Hand-Crafted Evaluation (HCE) with tapered terms, full tracing, and
// personality multipliers.

#include <chess.hpp>

#include "eval_trace.hpp"
#include "personality.hpp"

namespace regence {

class Evaluator {
   public:
    // Evaluates `board` from the side-to-move's perspective (centipawns).
    // `engine` is the colour the personality plays: aggression/caution are
    // applied asymmetrically relative to it. When `trace` is non-null the full
    // breakdown is written into it.
    static int evaluate(const chess::Board& board, const Personality& personality, chess::Color engine,
                        EvalTrace* trace = nullptr);

    // Objective (neutral personality) breakdown of a position.
    static EvalTrace trace(const chess::Board& board);

    // Centipawn piece values used by SEE / MVV-LVA (king = very large).
    static int see_value(chess::PieceType pt);

    // Game phase in [0, MAX_PHASE]; MAX_PHASE == full middlegame material.
    static int phase(const chess::Board& board);
};

}  // namespace regence
