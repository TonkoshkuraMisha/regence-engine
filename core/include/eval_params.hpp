#pragma once
// Tunable evaluation parameters (ARCHITECTURE.md §10.2): one flat vector of {mg, eg} scores, read by the
// evaluator through one process-wide active copy. Group offsets are compile-time constants, so the hot path indexes
// the vector directly.

#include <array>
#include <cstdint>
#include <string_view>

#include "eval_trace.hpp"

namespace regence {

struct ParamGroup {
    std::string_view name;
    int offset;
    int size;
};

// Offsets of the groups in EvalParams::v, in the order of ARCHITECTURE.md §10.2.
enum ParamOffset : std::int16_t {
    P_MATERIAL = 0,                                // 5: pawn .. queen
    P_PSQT = P_MATERIAL + 5,                       // 6 x 64: piece type * 64 + table square (a8 = 0)
    P_BISHOP_PAIR = P_PSQT + 6 * 64,               // 1
    P_DOUBLED = P_BISHOP_PAIR + 1,                 // 1
    P_ISOLATED = P_DOUBLED + 1,                    // 1
    P_BACKWARD = P_ISOLATED + 1,                   // 1
    P_CONNECTED = P_BACKWARD + 1,                  // 8: relative rank
    P_PASSED = P_CONNECTED + 8,                    // 8: relative rank
    P_MOBILITY = P_PASSED + 8,                     // 4: knight .. queen
    P_KING_SHIELD = P_MOBILITY + 4,                // 1
    P_KING_MISSING_SHIELD = P_KING_SHIELD + 1,     // 1
    P_KING_SEMIOPEN_FILE = P_KING_MISSING_SHIELD + 1,
    P_KING_OPEN_FILE = P_KING_SEMIOPEN_FILE + 1,
    P_THREAT_BY_PAWN = P_KING_OPEN_FILE + 1,
    P_THREAT_MINOR_ON_MAJOR = P_THREAT_BY_PAWN + 1,
    P_THREAT_ROOK_ON_QUEEN = P_THREAT_MINOR_ON_MAJOR + 1,
    P_HANGING_PIECE = P_THREAT_ROOK_ON_QUEEN + 1,
    P_HANGING_PAWN = P_HANGING_PIECE + 1,
    P_SPACE = P_HANGING_PAWN + 1,
    P_KNIGHT_OUTPOST = P_SPACE + 1,
    P_BISHOP_OUTPOST = P_KNIGHT_OUTPOST + 1,
    P_ROOK_OPEN_FILE = P_BISHOP_OUTPOST + 1,
    P_ROOK_SEMIOPEN_FILE = P_ROOK_OPEN_FILE + 1,
    P_ROOK_SEVENTH = P_ROOK_SEMIOPEN_FILE + 1,
    P_TEMPO = P_ROOK_SEVENTH + 1,
    P_COUNT = P_TEMPO + 1,
};

inline constexpr std::array<ParamGroup, 30> PARAM_GROUPS = {{
    {"material", P_MATERIAL, 5},
    {"psqt_pawn", P_PSQT + 0 * 64, 64},
    {"psqt_knight", P_PSQT + 1 * 64, 64},
    {"psqt_bishop", P_PSQT + 2 * 64, 64},
    {"psqt_rook", P_PSQT + 3 * 64, 64},
    {"psqt_queen", P_PSQT + 4 * 64, 64},
    {"psqt_king", P_PSQT + 5 * 64, 64},
    {"bishop_pair", P_BISHOP_PAIR, 1},
    {"doubled", P_DOUBLED, 1},
    {"isolated", P_ISOLATED, 1},
    {"backward", P_BACKWARD, 1},
    {"connected", P_CONNECTED, 8},
    {"passed", P_PASSED, 8},
    {"mobility", P_MOBILITY, 4},
    {"king_shield", P_KING_SHIELD, 1},
    {"king_missing_shield", P_KING_MISSING_SHIELD, 1},
    {"king_semiopen_file", P_KING_SEMIOPEN_FILE, 1},
    {"king_open_file", P_KING_OPEN_FILE, 1},
    {"threat_by_pawn", P_THREAT_BY_PAWN, 1},
    {"threat_minor_on_major", P_THREAT_MINOR_ON_MAJOR, 1},
    {"threat_rook_on_queen", P_THREAT_ROOK_ON_QUEEN, 1},
    {"hanging_piece", P_HANGING_PIECE, 1},
    {"hanging_pawn", P_HANGING_PAWN, 1},
    {"space", P_SPACE, 1},
    {"knight_outpost", P_KNIGHT_OUTPOST, 1},
    {"bishop_outpost", P_BISHOP_OUTPOST, 1},
    {"rook_open_file", P_ROOK_OPEN_FILE, 1},
    {"rook_semiopen_file", P_ROOK_SEMIOPEN_FILE, 1},
    {"rook_seventh", P_ROOK_SEVENTH, 1},
    {"tempo", P_TEMPO, 1},
}};

struct EvalParams {
    std::array<Score, P_COUNT> v{};
};

// Coefficients of one evaluation (White minus Black per parameter) and the non-tunable part.
struct EvalCoeffs {
    std::array<int, P_COUNT> count{};
    Score fixed{};  // king danger, White minus Black, untapered
};

inline constexpr int PARAM_LIMIT = 10'000;  // |mg|, |eg| accepted by `eval_params set`

}  // namespace regence
