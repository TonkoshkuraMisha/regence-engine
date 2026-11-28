#pragma once
// Tactical motifs of a line of moves (ARCHITECTURE.md §6.7, M16): pure analysis of the positions along the line.
// Runs after a search (analyze_move, the `motifs` command), never inside it: it allocates.

#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

#include <chess.hpp>

#include "json_writer.hpp"

namespace regence {

// In the order of the table in §6.7, which is also the order of motifs of one ply.
enum class MotifKind : std::uint8_t {
    HANGING_PIECE,
    FORK,
    PIN,
    SKEWER,
    DISCOVERED_ATTACK,
    DISCOVERED_CHECK,
    DOUBLE_CHECK,
    REMOVAL_OF_DEFENDER,
    DEFLECTION,
    ATTRACTION,
    TRAPPED_PIECE,
    MATE,
    BACK_RANK_MATE,
    SMOTHERED_MATE,
    INTERMEZZO,
    X_RAY,
    OVERLOADED_DEFENDER,
};
inline constexpr std::size_t MOTIF_NB = 17;
inline constexpr std::array<const char*, MOTIF_NB> MOTIF_NAMES = {
    "hanging_piece",
    "fork",
    "pin",
    "skewer",
    "discovered_attack",
    "discovered_check",
    "double_check",
    "removal_of_defender",
    "deflection",
    "attraction",
    "trapped_piece",
    "mate",
    "back_rank_mate",
    "smothered_mate",
    "intermezzo",
    "x_ray",
    "overloaded_defender",
};
// Only the first plies of a line are examined (the tactic a coach names starts near the root).
inline constexpr int MOTIF_MAX_PLIES = 12;

struct Motif {
    MotifKind kind{};
    int ply = 0;                              // index of the move in the line
    chess::Color side = chess::Color::WHITE;  // the side that made that move
    chess::Move move{};
    std::vector<chess::Square> squares;  // as listed per motif in §6.7
    // The piece on each square after the move; for the captured piece of hanging_piece / removal_of_defender, it.
    std::vector<chess::Piece> pieces;
};

// The motifs of `line` played from `start`, ordered by ply, then by kind. Every move must be legal.
[[nodiscard]] std::vector<Motif> detect_motifs(const chess::Board& start, const std::vector<chess::Move>& line);

// The motifs as a JSON array of Motif objects (§6.7); `start` and `line` give each motif's SAN.
void write_motifs(JsonWriter& w, const chess::Board& start, const std::vector<chess::Move>& line,
                  const std::vector<Motif>& motifs, bool chess960);

}  // namespace regence
