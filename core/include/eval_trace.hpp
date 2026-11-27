#pragma once
// Structured, human-interpretable decomposition of a static evaluation.
//
// Every evaluation term is accumulated per colour as a tapered (midgame,
// endgame) pair. The final evaluation is *exactly* the sum of the per-term
// tapered contributions, so a coach can attribute every centipawn.

#include <array>
#include <cstdint>
#include <string>

namespace regence {

enum Term : std::uint8_t {
    T_MATERIAL,
    T_PSQT,
    T_PAWNS,
    T_MOBILITY,
    T_KING_SAFETY,
    T_THREATS,
    T_SPACE,
    T_TEMPO,
    TERM_NB
};

inline constexpr std::array<const char*, TERM_NB> TERM_NAMES = {
    "material", "psqt", "pawn_structure", "mobility", "king_safety", "threats", "space_and_outposts", "tempo"};

enum Feature : std::uint8_t {
    F_PAWNS,
    F_KNIGHTS,
    F_BISHOPS,
    F_ROOKS,
    F_QUEENS,
    F_BISHOP_PAIR,
    F_PASSED,
    F_DOUBLED,
    F_ISOLATED,
    F_BACKWARD,
    F_CONNECTED,
    F_MOBILITY,
    F_KING_SHIELD,
    F_KING_OPEN_FILES,
    F_KING_ATTACKERS,     // enemy pieces attacking this side's king zone
    F_KING_ATTACK_UNITS,  // weighted pressure on this side's king zone
    F_HANGING,            // this side's pieces attacked and undefended
    F_THREATENED,         // this side's pieces attacked by a cheaper piece
    F_OUTPOSTS,
    F_ROOK_OPEN_FILES,
    F_ROOK_SEMIOPEN_FILES,
    F_ROOK_SEVENTH,
    F_SPACE,
    FEATURE_NB
};

inline constexpr std::array<const char*, FEATURE_NB> FEATURE_NAMES = {"pawns",
                                                                      "knights",
                                                                      "bishops",
                                                                      "rooks",
                                                                      "queens",
                                                                      "bishop_pair",
                                                                      "passed_pawns",
                                                                      "doubled_pawns",
                                                                      "isolated_pawns",
                                                                      "backward_pawns",
                                                                      "connected_pawns",
                                                                      "mobility",
                                                                      "king_shield",
                                                                      "king_open_files",
                                                                      "king_attackers",
                                                                      "king_attack_units",
                                                                      "hanging_pieces",
                                                                      "threatened_pieces",
                                                                      "outposts",
                                                                      "rook_open_files",
                                                                      "rook_semiopen_files",
                                                                      "rooks_on_seventh",
                                                                      "space"};

struct Score {
    int mg = 0;
    int eg = 0;

    constexpr Score() = default;
    constexpr Score(int m, int e) : mg(m), eg(e) {}
    constexpr bool operator==(const Score&) const = default;

    constexpr Score& operator+=(const Score& o) {
        mg += o.mg;
        eg += o.eg;
        return *this;
    }
    constexpr Score& operator-=(const Score& o) {
        mg -= o.mg;
        eg -= o.eg;
        return *this;
    }
    constexpr Score operator+(const Score& o) const { return {mg + o.mg, eg + o.eg}; }
    constexpr Score operator-(const Score& o) const { return {mg - o.mg, eg - o.eg}; }
    constexpr Score operator-() const { return {-mg, -eg}; }
    constexpr Score operator*(int k) const { return {mg * k, eg * k}; }
};

inline constexpr int MAX_PHASE = 24;

// Linear interpolation between midgame and endgame. Integer division truncates
// toward zero, so taper(-s) == -taper(s): colour-symmetric by construction.
constexpr int taper(const Score& s, int phase) { return (s.mg * phase + s.eg * (MAX_PHASE - phase)) / MAX_PHASE; }

// Scales a score by a percentage (100 == unchanged). Symmetric under negation.
constexpr Score scale_pct(const Score& s, int pct) { return {s.mg * pct / 100, s.eg * pct / 100}; }

struct EvalTrace {
    // terms[t][c]: raw (unweighted) score of colour c for term t.
    std::array<std::array<Score, 2>, TERM_NB> terms{};
    // features[f][c]: integer counts describing the position for colour c.
    std::array<std::array<int, 2>, FEATURE_NB> features{};
    // cp[t]: final white-POV centipawn contribution of term t (weighted, tapered).
    std::array<int, TERM_NB> cp{};
    int phase = 0;
    int total = 0;  // white POV, == sum(cp)
    bool white_to_move = true;

    [[nodiscard]] int total_stm() const { return white_to_move ? total : -total; }

    [[nodiscard]] std::string to_json(const std::string& fen) const {
        std::string s;
        s.reserve(2048);
        s += "{\"fen\":\"";
        s += fen;
        s += "\",\"side_to_move\":\"";
        s += white_to_move ? "white" : "black";
        s += "\",\"phase\":" + std::to_string(phase);
        s += ",\"total\":" + std::to_string(total);
        s += ",\"total_stm\":" + std::to_string(total_stm());
        s += ",\"terms\":{";
        for (int t = 0; t < TERM_NB; ++t) {
            if (t) s += ',';
            s += '"';
            s += TERM_NAMES[t];
            s += "\":{\"white\":{\"mg\":" + std::to_string(terms[t][0].mg) +
                 ",\"eg\":" + std::to_string(terms[t][0].eg) + "},\"black\":{\"mg\":" + std::to_string(terms[t][1].mg) +
                 ",\"eg\":" + std::to_string(terms[t][1].eg) + "},\"cp\":" + std::to_string(cp[t]) + "}";
        }
        s += "},\"features\":{";
        for (int c = 0; c < 2; ++c) {
            if (c) s += ',';
            s += c == 0 ? "\"white\":{" : "\"black\":{";
            for (int f = 0; f < FEATURE_NB; ++f) {
                if (f) s += ',';
                s += '"';
                s += FEATURE_NAMES[f];
                s += "\":" + std::to_string(features[f][c]);
            }
            s += '}';
        }
        s += "}}";
        return s;
    }
};

}  // namespace regence
