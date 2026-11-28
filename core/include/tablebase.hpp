#pragma once
// Syzygy endgame tablebases through Fathom (ARCHITECTURE.md §4, "Tablebases").
// Fathom keeps one process-wide set of tables: init() must not run while a search probes.

#include <cstdint>
#include <string>
#include <vector>

#include <chess.hpp>

namespace regence::tb {

// Win/draw/loss of the side to move; cursed wins and blessed losses are draws under the 50-move rule.
enum class Wdl : std::int8_t { Loss = -2, BlessedLoss = -1, Draw = 0, CursedWin = 1, Win = 2 };
// The name of `analyze_move.tablebase` (ARCHITECTURE.md §6.4): "win", "cursed_win", "draw", "blessed_loss", "loss".
[[nodiscard]] const char* wdl_name(Wdl w);

// Loads the tables found in `path` (directories separated by ';' on Windows, ':' elsewhere); an empty path or
// "<empty>" unloads them. Returns the largest piece count available (0 when nothing was found).
int init(const std::string& path);

// Largest piece count available, 0 when no tables are loaded.
[[nodiscard]] int largest();

// WDL probe of `board` for the side to move. False when the position cannot be probed: castling rights, a 50-move
// counter above 0, more pieces than the tables hold, or a missing table. No allocation.
[[nodiscard]] bool probe_wdl(const chess::Board& board, Wdl& out);

struct RootMove {
    chess::Move move{};
    int rank = 0;  // 1000 = a win the 50-move rule cannot spoil, 0 = draw, -1000 = a loss that cannot be saved
    Wdl wdl = Wdl::Draw;
};

// Ranks every legal move of `board` with DTZ (`used_dtz` = true) or, when a DTZ table is missing, with WDL.
// `has_repeated`: the position occurred before. False when the root cannot be probed. Allocates (root only).
bool rank_root(const chess::Board& board, bool has_repeated, std::vector<RootMove>& out, bool& used_dtz);

}  // namespace regence::tb
