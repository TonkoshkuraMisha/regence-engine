#include "uci_ext.hpp"

// Coaching commands `analyse`, `explain` and `analyze_move` (ARCHITECTURE.md §6): request parsing on the protocol
// thread, the analysis itself (analysis.hpp) on the worker thread.

#include <algorithm>

#include "uci_parse.hpp"

namespace regence {

using namespace chess;

void UciEngine::cmd_analyse(const std::vector<std::string>& t) {
    SearchLimits lim;
    bool traces = false;
    std::string err;
    lim.multipv = multipv_;
    if (!parse_limits(t, 1, lim, traces, err)) {
        emit_error("analyse", err);
        return;
    }
    if (lim.depth == 0 && lim.movetime == 0 && lim.nodes == 0) lim.depth = 8;

    const Board root = board_;
    launch([this, lim, root, traces]() {
        const PositionAnalysis a = analyze_position(searcher_, root, lim);
        emit("analysis " + position_analysis_json(a, searcher_.evaluator(), personality_.name, traces, chess960_));
    });
}

void UciEngine::cmd_explain(const std::vector<std::string>& t) {
    if (t.size() < 2) {
        emit_error("explain", "usage: explain <uci-move> [depth N] [movetime MS]");
        return;
    }
    const Move user = legal_uci_move(board_, t[1]);
    if (user == Move::NO_MOVE) {
        emit_error("explain", "illegal move: " + t[1]);
        return;
    }
    SearchLimits lim;
    bool traces = true;
    std::string err;
    if (!parse_limits(t, 2, lim, traces, err)) {
        emit_error("explain", err);
        return;
    }
    if (lim.depth == 0 && lim.movetime == 0 && lim.nodes == 0) lim.depth = 8;
    lim.multipv = 1;

    const Board root = board_;
    launch([this, lim, root, user]() {
        const Explanation e = explain_move(searcher_, root, user, lim);
        emit("explain " + explanation_json(e, searcher_.evaluator(), chess960_));
    });
}

void UciEngine::cmd_analyze_move(const std::vector<std::string>& t) {
    // analyze_move move <uci> [depth N] [multipv K] [movetime MS]
    std::string move_text;
    bool has_move = false;
    SearchLimits lim;
    int requested_multipv = 1;
    for (std::size_t i = 1; i < t.size(); i += 2) {
        const std::string k = lower(t[i]);
        if (k != "move" && k != "depth" && k != "multipv" && k != "movetime") {
            emit_error("analyze_move", "unknown parameter '" + t[i] +
                                           "' (usage: analyze_move move <uci> [depth N] [multipv K] [movetime MS])");
            return;
        }
        if (i + 1 >= t.size()) {
            emit_error("analyze_move", "missing value for '" + k + "'");
            return;
        }
        if (k == "move") {
            move_text = t[i + 1];
            has_move = true;
            continue;
        }
        long long v = 0;
        if (!parse_int(t[i + 1], v) || v < 1) {
            emit_error("analyze_move", "'" + k + "' must be a positive integer, got " + t[i + 1]);
            return;
        }
        if (k == "depth")
            lim.depth = static_cast<int>(std::min<long long>(v, Searcher::MAX_DEPTH));
        else if (k == "multipv")
            requested_multipv = static_cast<int>(std::min<long long>(v, 64));
        else
            lim.movetime = v;
    }
    if (!has_move) {
        emit_error("analyze_move", "missing 'move <uci>' (usage: analyze_move move <uci> [depth N] [multipv K])");
        return;
    }
    Movelist legal;
    movegen::legalmoves(legal, board_);
    if (legal.empty()) {
        emit_error("analyze_move", "no legal moves in this position");
        return;
    }
    const Move played = legal_uci_move(board_, move_text);
    if (played == Move::NO_MOVE) {
        emit_error("analyze_move", "illegal move: " + move_text);
        return;
    }
    if (lim.depth == 0 && lim.movetime == 0) lim.depth = 10;
    lim.multipv = std::min(requested_multipv, static_cast<int>(legal.size()));

    const Board root = board_;
    launch([this, lim, root, played]() {
        const std::optional<MoveAnalysis> a = analyze_move(searcher_, root, played, lim);
        if (!a) {
            emit_error("analyze_move", "search produced no result");
            return;
        }
        emit("analyze_move " + move_analysis_json(*a, searcher_.evaluator(), chess960_));
    });
}

}  // namespace regence
