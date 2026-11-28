#include "uci_ext.hpp"

// Coaching commands `analyse`, `explain` and `analyze_move` (ARCHITECTURE.md §6): request parsing on the protocol
// thread, the analysis itself (analysis.hpp) on the worker thread; `motifs` (§6.7) answers at once.

#include <algorithm>

#include "motifs.hpp"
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

void UciEngine::cmd_motifs(const std::vector<std::string>& t) {
    std::size_t i = 1;
    const bool with_quiet = i < t.size() && lower(t[i]) == "quiet";
    if (with_quiet) ++i;
    if (i < t.size()) {
        if (lower(t[i]) != "moves") {
            emit_error("motifs", "unknown parameter: " + t[i] + " (usage: motifs [quiet] [moves <m>...])");
            return;
        }
        ++i;
    }
    Board b = board_;
    std::vector<Move> line;
    for (int ply = 1; i < t.size(); ++i, ++ply) {
        Move m = legal_uci_move(b, t[i]);
        if (m == Move::NO_MOVE) m = legal_san_move(b, t[i]);
        if (m == Move::NO_MOVE) {
            emit_error("motifs", "ply " + std::to_string(ply) + ": illegal move " + t[i]);
            return;
        }
        line.push_back(m);
        b.makeMove(m);
    }
    // `quiet`: the line continues by the neutral quiescence search to a quiet leaf, like an analyze_move line.
    std::vector<Move> extension;
    if (with_quiet) {
        const Personality saved = searcher_.personality();
        searcher_.set_personality(Personality{});
        extension = searcher_.quiescence_line(b);
        searcher_.set_personality(saved);
    }
    JsonWriter w;
    w.begin_object().field("fen", board_.getFen()).key("moves").begin_array();
    for (const Move& m : line) w.value(move_str(m));
    w.end_array().key("quiet_moves").begin_array();
    for (const Move& m : extension) w.value(move_str(m));
    w.end_array().key("motifs");
    line.insert(line.end(), extension.begin(), extension.end());
    write_motifs(w, board_, line, detect_motifs(board_, line), chess960_);
    w.end_object();
    emit("motifs " + w.str());
}

}  // namespace regence
