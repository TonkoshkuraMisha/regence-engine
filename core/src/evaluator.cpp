#include "evaluator.hpp"

#include <algorithm>
#include <bit>
#include <cstdint>

namespace regence {

using namespace chess;
using U64 = std::uint64_t;

namespace {

enum : std::uint8_t { PAWN = 0, KNIGHT = 1, BISHOP = 2, ROOK = 3, QUEEN = 4, KING = 5 };

// ---------------------------------------------------------------------------
// Material and piece-square tables (PeSTO-style values). Tables are laid out
// visually from White's side: index 0 == a8, index 63 == h1. A white piece on
// square sq (a1 == 0) reads index sq ^ 56; a black piece reads index sq.
// ---------------------------------------------------------------------------
constexpr int MG_VALUE[6] = {82, 337, 365, 477, 1025, 0};
constexpr int EG_VALUE[6] = {94, 281, 297, 512, 936, 0};
constexpr int PHASE_INC[6] = {0, 1, 1, 2, 4, 0};
constexpr int SEE_VALUE[6] = {100, 320, 330, 500, 950, 20000};

// clang-format off
constexpr int MG_PSQT[6][64] = {
    {   0,   0,   0,   0,   0,   0,   0,   0,
       98, 134,  61,  95,  68, 126,  34, -11,
       -6,   7,  26,  31,  65,  56,  25, -20,
      -14,  13,   6,  21,  23,  12,  17, -23,
      -27,  -2,  -5,  12,  17,   6,  10, -25,
      -26,  -4,  -4, -10,   3,   3,  33, -12,
      -35,  -1, -20, -23, -15,  24,  38, -22,
        0,   0,   0,   0,   0,   0,   0,   0},
    {-167, -89, -34, -49,  61, -97, -15,-107,
      -73, -41,  72,  36,  23,  62,   7, -17,
      -47,  60,  37,  65,  84, 129,  73,  44,
       -9,  17,  19,  53,  37,  69,  18,  22,
      -13,   4,  16,  13,  28,  19,  21,  -8,
      -23,  -9,  12,  10,  19,  17,  25, -16,
      -29, -53, -12,  -3,  -1,  18, -14, -19,
     -105, -21, -58, -33, -17, -28, -19, -23},
    { -29,   4, -82, -37, -25, -42,   7,  -8,
      -26,  16, -18, -13,  30,  59,  18, -47,
      -16,  37,  43,  40,  35,  50,  37,  -2,
       -4,   5,  19,  50,  37,  37,   7,  -2,
       -6,  13,  13,  26,  34,  12,  10,   4,
        0,  15,  15,  15,  14,  27,  18,  10,
        4,  15,  16,   0,   7,  21,  33,   1,
      -33,  -3, -14, -21, -13, -12, -39, -21},
    {  32,  42,  32,  51,  63,   9,  31,  43,
       27,  32,  58,  62,  80,  67,  26,  44,
       -5,  19,  26,  36,  17,  45,  61,  16,
      -24, -11,   7,  26,  24,  35,  -8, -20,
      -36, -26, -12,  -1,   9,  -7,   6, -23,
      -45, -25, -16, -17,   3,   0,  -5, -33,
      -44, -16, -20,  -9,  -1,  11,  -6, -71,
      -19, -13,   1,  17,  16,   7, -37, -26},
    { -28,   0,  29,  12,  59,  44,  43,  45,
      -24, -39,  -5,   1, -16,  57,  28,  54,
      -13, -17,   7,   8,  29,  56,  47,  57,
      -27, -27, -16, -16,  -1,  17,  -2,   1,
       -9, -26,  -9, -10,  -2,  -4,   3,  -3,
      -14,   2, -11,  -2,  -5,   2,  14,   5,
      -35,  -8,  11,   2,   8,  15,  -3,   1,
       -1, -18,  -9,  10, -15, -25, -31, -50},
    { -65,  23,  16, -15, -56, -34,   2,  13,
       29,  -1, -20,  -7,  -8,  -4, -38, -29,
       -9,  24,   2, -16, -20,   6,  22, -22,
      -17, -20, -12, -27, -30, -25, -14, -36,
      -49,  -1, -27, -39, -46, -44, -33, -51,
      -14, -14, -22, -46, -44, -30, -15, -27,
        1,   7,  -8, -64, -43, -16,   9,   8,
      -15,  36,  12, -54,   8, -28,  24,  14},
};

constexpr int EG_PSQT[6][64] = {
    {   0,   0,   0,   0,   0,   0,   0,   0,
      178, 173, 158, 134, 147, 132, 165, 187,
       94, 100,  85,  67,  56,  53,  82,  84,
       32,  24,  13,   5,  -2,   4,  17,  17,
       13,   9,  -3,  -7,  -7,  -8,   3,  -1,
        4,   7,  -6,   1,   0,  -5,  -1,  -8,
       13,   8,   8,  10,  13,   0,   2,  -7,
        0,   0,   0,   0,   0,   0,   0,   0},
    { -58, -38, -13, -28, -31, -27, -63, -99,
      -25,  -8, -25,  -2,  -9, -25, -24, -52,
      -24, -20,  10,   9,  -1,  -9, -19, -41,
      -17,   3,  22,  22,  22,  11,   8, -18,
      -18,  -6,  16,  25,  16,  17,   4, -18,
      -23,  -3,  -1,  15,  10,  -3, -20, -22,
      -42, -20, -10,  -5,  -2, -20, -23, -44,
      -29, -51, -23, -15, -22, -18, -50, -64},
    { -14, -21, -11,  -8,  -7,  -9, -17, -24,
       -8,  -4,   7, -12,  -3, -13,  -4, -14,
        2,  -8,   0,  -1,  -2,   6,   0,   4,
       -3,   9,  12,   9,  14,  10,   3,   2,
       -6,   3,  13,  19,   7,  10,  -3,  -9,
      -12,  -3,   8,  10,  13,   3,  -7, -15,
      -14, -18,  -7,  -1,   4,  -9, -15, -27,
      -23,  -9, -23,  -5,  -9, -16,  -5, -17},
    {  13,  10,  18,  15,  12,  12,   8,   5,
       11,  13,  13,  11,  -3,   3,   8,   3,
        7,   7,   7,   5,   4,  -3,  -5,  -3,
        4,   3,  13,   1,   2,   1,  -1,   2,
        3,   5,   8,   4,  -5,  -6,  -8, -11,
       -4,   0,  -5,  -1,  -7, -12,  -8, -16,
       -6,  -6,   0,   2,  -9,  -9, -11,  -3,
       -9,   2,   3,  -1,  -5, -13,   4, -20},
    {  -9,  22,  22,  27,  27,  19,  10,  20,
      -17,  20,  32,  41,  58,  25,  30,   0,
      -20,   6,   9,  49,  47,  35,  19,   9,
        3,  22,  24,  45,  57,  40,  57,  36,
      -18,  28,  19,  47,  31,  34,  39,  23,
      -16, -27,  15,   6,   9,  17,  10,   5,
      -22, -23, -30, -16, -16, -23, -36, -32,
      -33, -28, -22, -43,  -5, -32, -20, -41},
    { -74, -35, -18, -18, -11,  15,   4, -17,
      -12,  17,  14,  17,  17,  38,  23,  11,
       10,  17,  23,  15,  20,  45,  44,  13,
       -8,  22,  24,  27,  26,  33,  26,   3,
      -18,  -4,  21,  24,  27,  23,   9, -11,
      -19,  -3,  11,  21,  23,  16,   7,  -9,
      -27, -11,   4,  13,  14,   4,  -5, -17,
      -53, -34, -21, -11, -28, -14, -24, -43},
};
// clang-format on

// Pawn structure.
constexpr Score DOUBLED{-10, -25};
constexpr Score ISOLATED{-10, -15};
constexpr Score BACKWARD{-8, -10};
constexpr int PASSED_MG[8] = {0, 5, 10, 18, 30, 50, 80, 0};
constexpr int PASSED_EG[8] = {0, 10, 18, 30, 50, 80, 120, 0};
constexpr Score BISHOP_PAIR{30, 50};

// Mobility: (count - baseline) * weight.
constexpr int MOB_BASE[6] = {0, 4, 6, 7, 13, 0};
constexpr int MOB_MG[6] = {0, 4, 5, 2, 1, 0};
constexpr int MOB_EG[6] = {0, 4, 5, 4, 2, 0};

// King safety.
constexpr int KING_ATTACK_WEIGHT[6] = {0, 2, 2, 3, 5, 0};
constexpr int SHIELD_PAWN_MG = 12;
constexpr int MISSING_SHIELD_MG = 10;
constexpr int SEMIOPEN_NEAR_KING_MG = 10;
constexpr int OPEN_NEAR_KING_MG = 15;

// Threats.
constexpr Score THREAT_BY_PAWN{45, 35};
constexpr Score THREAT_BY_MINOR_ON_MAJOR{30, 20};
constexpr Score THREAT_BY_ROOK_ON_QUEEN{30, 20};
constexpr Score HANGING_PIECE{40, 25};
constexpr Score HANGING_PAWN{8, 12};

// Space / piece activity.
constexpr int SPACE_MG = 2;
constexpr Score KNIGHT_OUTPOST{30, 20};
constexpr Score BISHOP_OUTPOST{18, 8};
constexpr Score ROOK_OPEN_FILE{25, 10};
constexpr Score ROOK_SEMIOPEN_FILE{12, 6};
constexpr Score ROOK_SEVENTH{15, 25};

constexpr Score TEMPO{18, 10};

// Connected pawns: {5 + 2 * rr, 3 + 2 * rr} by relative rank rr.
constexpr Score connected_default(int rr) { return {5 + 2 * rr, 3 + 2 * rr}; }

constexpr EvalParams make_default_params() {
    EvalParams p;
    for (int pt = 0; pt < 5; ++pt) p.v[P_MATERIAL + pt] = {MG_VALUE[pt], EG_VALUE[pt]};
    for (int pt = 0; pt < 6; ++pt)
        for (int i = 0; i < 64; ++i) p.v[P_PSQT + pt * 64 + i] = {MG_PSQT[pt][i], EG_PSQT[pt][i]};
    p.v[P_BISHOP_PAIR] = BISHOP_PAIR;
    p.v[P_DOUBLED] = DOUBLED;
    p.v[P_ISOLATED] = ISOLATED;
    p.v[P_BACKWARD] = BACKWARD;
    for (int r = 0; r < 8; ++r) {
        p.v[P_CONNECTED + r] = connected_default(r);
        p.v[P_PASSED + r] = {PASSED_MG[r], PASSED_EG[r]};
    }
    for (int pt = KNIGHT; pt <= QUEEN; ++pt) p.v[P_MOBILITY + pt - KNIGHT] = {MOB_MG[pt], MOB_EG[pt]};
    p.v[P_KING_SHIELD] = {SHIELD_PAWN_MG, 0};
    p.v[P_KING_MISSING_SHIELD] = {-MISSING_SHIELD_MG, 0};
    p.v[P_KING_SEMIOPEN_FILE] = {-SEMIOPEN_NEAR_KING_MG, 0};
    p.v[P_KING_OPEN_FILE] = {-OPEN_NEAR_KING_MG, 0};
    p.v[P_THREAT_BY_PAWN] = THREAT_BY_PAWN;
    p.v[P_THREAT_MINOR_ON_MAJOR] = THREAT_BY_MINOR_ON_MAJOR;
    p.v[P_THREAT_ROOK_ON_QUEEN] = THREAT_BY_ROOK_ON_QUEEN;
    p.v[P_HANGING_PIECE] = HANGING_PIECE;
    p.v[P_HANGING_PAWN] = HANGING_PAWN;
    p.v[P_SPACE] = {SPACE_MG, 0};
    p.v[P_KNIGHT_OUTPOST] = KNIGHT_OUTPOST;
    p.v[P_BISHOP_OUTPOST] = BISHOP_OUTPOST;
    p.v[P_ROOK_OPEN_FILE] = ROOK_OPEN_FILE;
    p.v[P_ROOK_SEMIOPEN_FILE] = ROOK_SEMIOPEN_FILE;
    p.v[P_ROOK_SEVENTH] = ROOK_SEVENTH;
    p.v[P_TEMPO] = TEMPO;
    return p;
}

constexpr EvalParams DEFAULT_PARAMS = make_default_params();
// The active parameters. Changed only while no search runs (`eval_params` is handled when the engine is idle).
EvalParams g_params = DEFAULT_PARAMS;

constexpr U64 FILE_A_BB = 0x0101010101010101ULL;
constexpr U64 FILE_H_BB = FILE_A_BB << 7;
constexpr U64 file_bb(int f) { return FILE_A_BB << f; }
constexpr U64 rank_bb(int r) { return 0xFFULL << (8 * r); }
constexpr U64 bit(int sq) { return 1ULL << sq; }

inline int pop_lsb(U64& b) {
    const int s = std::countr_zero(b);
    b &= b - 1;
    return s;
}
inline int popcnt(U64 b) { return std::popcount(b); }

constexpr int relative_rank(int c, int sq) { return c == 0 ? (sq >> 3) : 7 - (sq >> 3); }

struct Masks {
    U64 adj[8]{};
    U64 forward_ranks[2][8]{};  // ranks strictly ahead of absolute rank r for colour c
    U64 passed[2][64]{};        // squares an enemy pawn must not occupy for sq to be passed
    U64 adj_front[2][64]{};     // adjacent-file squares ahead (future enemy pawn attackers)

    Masks() noexcept {
        for (int f = 0; f < 8; ++f) {
            if (f > 0) adj[f] |= file_bb(f - 1);
            if (f < 7) adj[f] |= file_bb(f + 1);
        }
        for (int r = 0; r < 8; ++r) {
            for (int rr = r + 1; rr < 8; ++rr) forward_ranks[0][r] |= rank_bb(rr);
            for (int rr = r - 1; rr >= 0; --rr) forward_ranks[1][r] |= rank_bb(rr);
        }
        for (int c = 0; c < 2; ++c)
            for (int sq = 0; sq < 64; ++sq) {
                const int f = sq & 7, r = sq >> 3;
                adj_front[c][sq] = forward_ranks[c][r] & adj[f];
                passed[c][sq] = forward_ranks[c][r] & (adj[f] | file_bb(f));
            }
    }
};

const Masks MASKS;

inline U64 pawn_attacks_bb(U64 pawns, int c) {
    if (c == 0) return ((pawns << 9) & ~FILE_A_BB) | ((pawns << 7) & ~FILE_H_BB);
    return ((pawns >> 7) & ~FILE_A_BB) | ((pawns >> 9) & ~FILE_H_BB);
}

inline U64 piece_attacks(int pt, int sq, U64 occ) {
    const Square s(sq);
    switch (pt) {
        case KNIGHT:
            return attacks::knight(s).getBits();
        case BISHOP:
            return attacks::bishop(s, Bitboard(occ)).getBits();
        case ROOK:
            return attacks::rook(s, Bitboard(occ)).getBits();
        case QUEEN:
            return attacks::queen(s, Bitboard(occ)).getBits();
        case KING:
            return attacks::king(s).getBits();
        default:
            return 0;
    }
}

inline Color color_of(int c) { return c == 0 ? Color(Color::WHITE) : Color(Color::BLACK); }
inline PieceType type_of(int pt) { return PieceType(static_cast<PieceType::underlying>(pt)); }

}  // namespace

int Evaluator::see_value(PieceType pt) {
    const int i = static_cast<int>(pt);
    return (i >= 0 && i < 6) ? SEE_VALUE[i] : 0;
}

int Evaluator::phase(const Board& board) {
    int ph = 0;
    for (int pt = KNIGHT; pt <= QUEEN; ++pt) ph += PHASE_INC[pt] * board.pieces(type_of(pt)).count();
    return std::min(ph, MAX_PHASE);
}

EvalTrace Evaluator::trace(const Board& board) {
    EvalTrace t;
    static const Personality neutral{};
    evaluate(board, neutral, board.sideToMove(), &t);
    return t;
}

const EvalParams& Evaluator::params() { return g_params; }
const EvalParams& Evaluator::default_params() { return DEFAULT_PARAMS; }
void Evaluator::set_params(const EvalParams& p) { g_params = p; }

int Evaluator::coefficients(const Board& board, EvalCoeffs& out) {
    out = EvalCoeffs{};
    static const Personality neutral{};
    EvalTrace t;
    evaluate_impl(board, neutral, board.sideToMove(), &t, nullptr, &out);
    return t.total;
}

int Evaluator::evaluate(const Board& board, const Personality& pers, Color engine, EvalTrace* out) {
    return evaluate_impl(board, pers, engine, out, nullptr, nullptr);
}

int Evaluator::evaluate(const Board& board, const Personality& pers, Color engine, PawnCache& pawns) {
    return evaluate_impl(board, pers, engine, nullptr, &pawns, nullptr);
}

int Evaluator::evaluate_impl(const Board& board, const Personality& pers, Color engine, EvalTrace* out,
                             PawnCache* pawns, EvalCoeffs* co) {
    EvalTrace local;
    EvalTrace& tr = out ? *out : local;
    auto& T = tr.terms;
    auto& F = tr.features;
    const auto& V = g_params.v;
    // Adds parameter `idx` n times to term `t` of colour `c`, and records the coefficient when asked.
    const auto add = [&](int t, int c, int idx, int n) {
        T[t][c] += V[static_cast<std::size_t>(idx)] * n;
        if (co != nullptr) co->count[static_cast<std::size_t>(idx)] += c == 0 ? n : -n;
    };

    U64 bb[2][6];
    U64 occ_c[2];
    for (int c = 0; c < 2; ++c) {
        for (int pt = 0; pt < 6; ++pt) bb[c][pt] = board.pieces(type_of(pt), color_of(c)).getBits();
        occ_c[c] = board.us(color_of(c)).getBits();
    }
    const U64 occ = occ_c[0] | occ_c[1];

    U64 pawn_att[2], attacked[2], attacked_by[2][6] = {}, king_zone[2];
    int king_sq[2];
    for (int c = 0; c < 2; ++c) {
        pawn_att[c] = pawn_attacks_bb(bb[c][PAWN], c);
        king_sq[c] = bb[c][KING] ? std::countr_zero(bb[c][KING]) : 0;
        const U64 katt = bb[c][KING] ? piece_attacks(KING, king_sq[c], occ) : 0;
        attacked_by[c][PAWN] = pawn_att[c];
        attacked_by[c][KING] = katt;
        attacked[c] = pawn_att[c] | katt;
        U64 zone = katt | (bb[c][KING]);
        zone |= c == 0 ? (zone << 8) : (zone >> 8);
        king_zone[c] = bb[c][KING] ? zone : 0;
    }

    // ---------------- Material, PSQT, phase ----------------
    int phase = 0;
    for (int c = 0; c < 2; ++c) {
        for (int pt = 0; pt < 6; ++pt) {
            U64 b = bb[c][pt];
            if (pt < KING) F[F_PAWNS + pt][c] = popcnt(b);
            while (b) {
                const int sq = pop_lsb(b);
                const int idx = c == 0 ? (sq ^ 56) : sq;
                if (pt < KING) add(T_MATERIAL, c, P_MATERIAL + pt, 1);
                add(T_PSQT, c, P_PSQT + pt * 64 + idx, 1);
                phase += PHASE_INC[pt];
            }
        }
        if (popcnt(bb[c][BISHOP]) >= 2) {
            add(T_MATERIAL, c, P_BISHOP_PAIR, 1);
            F[F_BISHOP_PAIR][c] = 1;
        }
    }
    phase = std::min(phase, MAX_PHASE);

    // ---------------- Pawn structure ----------------
    // Depends only on the pawn bitboards. A traced call always computes it (the feature counts are not
    // cached); the search path reads the cache on an exact match.
    PawnCache::Entry* pawn_entry = pawns != nullptr ? &pawns->slot(bb[0][PAWN], bb[1][PAWN]) : nullptr;
    const bool pawn_hit =
        pawn_entry != nullptr && pawn_entry->white == bb[0][PAWN] && pawn_entry->black == bb[1][PAWN];
    if (pawn_hit) {
        T[T_PAWNS][0] += pawn_entry->score[0];
        T[T_PAWNS][1] += pawn_entry->score[1];
    }
    for (int c = 0; c < 2 && !pawn_hit; ++c) {
        const int them = c ^ 1;
        const U64 P = bb[c][PAWN], E = bb[them][PAWN];
        for (int f = 0; f < 8; ++f) {
            const int n = popcnt(P & file_bb(f));
            if (n > 1) {
                add(T_PAWNS, c, P_DOUBLED, n - 1);
                F[F_DOUBLED][c] += n - 1;
            }
        }
        U64 b = P;
        while (b) {
            const int sq = pop_lsb(b);
            const int f = sq & 7, r = sq >> 3;
            const int rr = relative_rank(c, sq);
            const int stop = c == 0 ? sq + 8 : sq - 8;
            const bool isolated = (P & MASKS.adj[f]) == 0;
            const bool passed = (E & MASKS.passed[c][sq]) == 0;
            const bool supported = (pawn_att[c] & bit(sq)) != 0;
            const bool phalanx = (P & MASKS.adj[f] & rank_bb(r)) != 0;

            if (isolated) {
                add(T_PAWNS, c, P_ISOLATED, 1);
                F[F_ISOLATED][c]++;
            } else {
                const U64 support_behind = P & MASKS.adj[f] & ~MASKS.forward_ranks[c][r];
                const bool stop_attacked = stop >= 0 && stop < 64 && (pawn_att[them] & bit(stop));
                if (!support_behind && stop_attacked && !passed) {
                    add(T_PAWNS, c, P_BACKWARD, 1);
                    F[F_BACKWARD][c]++;
                }
            }
            if (supported || phalanx) {
                add(T_PAWNS, c, P_CONNECTED + rr, 1);
                F[F_CONNECTED][c]++;
            }
            if (passed) {
                add(T_PAWNS, c, P_PASSED + rr, 1);
                F[F_PASSED][c]++;
            }
        }
    }
    if (pawn_entry != nullptr && !pawn_hit) {
        pawn_entry->white = bb[0][PAWN];
        pawn_entry->black = bb[1][PAWN];
        pawn_entry->score = {T[T_PAWNS][0], T[T_PAWNS][1]};
    }

    // ---------------- Mobility, piece activity, king attacks ----------------
    int attackers_on[2] = {0, 0}, units_on[2] = {0, 0};
    for (int c = 0; c < 2; ++c) {
        const int them = c ^ 1;
        const U64 area = ~(occ_c[c] | pawn_att[them]);
        const U64 P = bb[c][PAWN], E = bb[them][PAWN];
        for (int pt = KNIGHT; pt <= QUEEN; ++pt) {
            U64 b = bb[c][pt];
            while (b) {
                const int sq = pop_lsb(b);
                const U64 att = piece_attacks(pt, sq, occ);
                attacked_by[c][pt] |= att;
                attacked[c] |= att;

                const int mob = popcnt(att & area);
                F[F_MOBILITY][c] += mob;
                add(T_MOBILITY, c, P_MOBILITY + pt - KNIGHT, mob - MOB_BASE[pt]);

                const U64 z = att & king_zone[them];
                if (z) {
                    attackers_on[them]++;
                    units_on[them] += KING_ATTACK_WEIGHT[pt] * popcnt(z);
                }

                const int rr = relative_rank(c, sq);
                const int f = sq & 7;
                if (pt == KNIGHT || pt == BISHOP) {
                    const bool outpost = rr >= 3 && rr <= 5 && (pawn_att[c] & bit(sq)) &&
                                         (E & MASKS.adj_front[c][sq]) == 0;
                    if (outpost) {
                        add(T_SPACE, c, pt == KNIGHT ? P_KNIGHT_OUTPOST : P_BISHOP_OUTPOST, 1);
                        F[F_OUTPOSTS][c]++;
                    }
                } else if (pt == ROOK) {
                    if (((P | E) & file_bb(f)) == 0) {
                        add(T_SPACE, c, P_ROOK_OPEN_FILE, 1);
                        F[F_ROOK_OPEN_FILES][c]++;
                    } else if ((P & file_bb(f)) == 0) {
                        add(T_SPACE, c, P_ROOK_SEMIOPEN_FILE, 1);
                        F[F_ROOK_SEMIOPEN_FILES][c]++;
                    }
                    if (rr == 6) {
                        add(T_SPACE, c, P_ROOK_SEVENTH, 1);
                        F[F_ROOK_SEVENTH][c]++;
                    }
                }
            }
        }
    }

    // ---------------- King safety ----------------
    for (int c = 0; c < 2; ++c) {
        if (!bb[c][KING]) continue;
        const int them = c ^ 1;
        const U64 P = bb[c][PAWN], E = bb[them][PAWN];
        const int k = king_sq[c];
        const int kf = k & 7, kr = k >> 3;
        U64 front = 0;
        for (int d = 1; d <= 2; ++d) {
            const int r = c == 0 ? kr + d : kr - d;
            if (r >= 0 && r < 8) front |= rank_bb(r);
        }
        for (int f = std::max(0, kf - 1); f <= std::min(7, kf + 1); ++f) {
            const U64 own = P & file_bb(f);
            if (own & front) {
                add(T_KING_SAFETY, c, P_KING_SHIELD, 1);
                F[F_KING_SHIELD][c]++;
            } else {
                add(T_KING_SAFETY, c, P_KING_MISSING_SHIELD, 1);
            }
            if (!own) {
                add(T_KING_SAFETY, c, P_KING_SEMIOPEN_FILE, 1);
                if (!(E & file_bb(f))) {
                    add(T_KING_SAFETY, c, P_KING_OPEN_FILE, 1);
                    F[F_KING_OPEN_FILES][c]++;
                }
            }
        }
        const int units = units_on[c];
        int danger;
        if (attackers_on[c] >= 2 || (attackers_on[c] >= 1 && bb[them][QUEEN]))
            danger = std::min(600, units * units / 4);
        else
            danger = units * 2;
        if (!bb[them][QUEEN]) danger /= 2;
        const Score danger_score{danger, danger / 4};
        T[T_KING_SAFETY][c] -= danger_score;
        if (co != nullptr) co->fixed -= c == 0 ? danger_score : -danger_score;
        F[F_KING_ATTACKERS][c] = attackers_on[c];
        F[F_KING_ATTACK_UNITS][c] = units;
    }

    // ---------------- Threats (by colour c against `them`) ----------------
    for (int c = 0; c < 2; ++c) {
        const int them = c ^ 1;
        const U64 minors = attacked_by[c][KNIGHT] | attacked_by[c][BISHOP];
        for (int pt = KNIGHT; pt <= QUEEN; ++pt) {
            U64 b = bb[them][pt];
            while (b) {
                const U64 s = bit(pop_lsb(b));
                bool threatened = false;
                if (pawn_att[c] & s) {
                    add(T_THREATS, c, P_THREAT_BY_PAWN, 1);
                    threatened = true;
                } else if (pt >= ROOK && (minors & s)) {
                    add(T_THREATS, c, P_THREAT_MINOR_ON_MAJOR, 1);
                    threatened = true;
                } else if (pt == QUEEN && (attacked_by[c][ROOK] & s)) {
                    add(T_THREATS, c, P_THREAT_ROOK_ON_QUEEN, 1);
                    threatened = true;
                }
                if (threatened) F[F_THREATENED][them]++;
                if ((attacked[c] & s) && !(attacked[them] & s)) {
                    add(T_THREATS, c, P_HANGING_PIECE, 1);
                    F[F_HANGING][them]++;
                }
            }
        }
        const U64 hanging_pawns = bb[them][PAWN] & attacked[c] & ~attacked[them];
        add(T_THREATS, c, P_HANGING_PAWN, popcnt(hanging_pawns));
    }

    // ---------------- Space ----------------
    constexpr U64 CENTER_FILES = (FILE_A_BB << 2) | (FILE_A_BB << 3) | (FILE_A_BB << 4) | (FILE_A_BB << 5);
    for (int c = 0; c < 2; ++c) {
        const int them = c ^ 1;
        const U64 P = bb[c][PAWN];
        const U64 ranks = c == 0 ? (rank_bb(1) | rank_bb(2) | rank_bb(3)) : (rank_bb(4) | rank_bb(5) | rank_bb(6));
        const U64 safe = CENTER_FILES & ranks & ~P & ~pawn_att[them];
        const U64 behind = c == 0 ? ((P >> 8) | (P >> 16) | (P >> 24)) : ((P << 8) | (P << 16) | (P << 24));
        const int count = popcnt(safe) + popcnt(safe & behind);
        F[F_SPACE][c] = count;
        add(T_SPACE, c, P_SPACE, count);
    }

    // ---------------- Tempo ----------------
    const int stm = board.sideToMove() == Color::WHITE ? 0 : 1;
    add(T_TEMPO, stm, P_TEMPO, 1);

    // ---------------- Personality weighting & taper ----------------
    const int eng = engine == Color::BLACK ? 1 : 0;
    int total = 0;
    for (int t = 0; t < TERM_NB; ++t) {
        int pct[2] = {pers.weights[t], pers.weights[t]};
        if (t == T_KING_SAFETY) {
            // Own king danger scaled by caution, enemy king danger by aggression.
            pct[eng] = pct[eng] * pers.caution / 100;
            pct[eng ^ 1] = pct[eng ^ 1] * pers.aggression / 100;
        } else if (t == T_THREATS) {
            pct[eng] = pct[eng] * pers.aggression / 100;
            pct[eng ^ 1] = pct[eng ^ 1] * pers.caution / 100;
        }
        const Score diff = scale_pct(T[t][0], pct[0]) - scale_pct(T[t][1], pct[1]);
        tr.cp[t] = taper(diff, phase);
        total += tr.cp[t];
    }

    tr.phase = phase;
    tr.total = total;
    tr.white_to_move = stm == 0;
    return stm == 0 ? total : -total;
}

}  // namespace regence
