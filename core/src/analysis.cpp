#include "analysis.hpp"

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <vector>

#include "personality.hpp"

namespace regence {

using namespace chess;

int normalized_cp(int score) {
    if (is_mate_score(score)) {
        const int m = std::min(std::abs(mate_in_moves(score)), 100);
        return score > 0 ? 2000 - m : -2000 + m;
    }
    return std::clamp(score, -1900, 1900);
}

double complexity_score(int legal_moves, int captures, int checks, bool in_check, int hanging, int king_attack_units,
                        int best_gap_cp, bool has_gap) {
    const double tau = std::min(1.0, (captures + checks) / 8.0);
    const double h = std::min(1.0, hanging / 2.0);
    const double kappa = std::min(1.0, std::max(0, king_attack_units) / 30.0);
    const double chi = in_check ? 1.0 : 0.0;
    const double g = has_gap ? std::min(1.0, std::max(0, best_gap_cp) / 300.0) : 0.0;
    const double b = std::min(1.0, legal_moves / 40.0);
    const double c = 0.25 * tau + 0.20 * h + 0.15 * kappa + 0.10 * chi + 0.25 * g + 0.05 * b;
    return std::clamp(c, 0.0, 1.0);
}

Complexity measure_complexity(const Evaluator& evaluator, const Board& root, const SearchResult& result) {
    Complexity c;
    Movelist legal;
    movegen::legalmoves(legal, root);
    c.legal_moves = static_cast<int>(legal.size());
    for (const Move& m : legal) {
        if (root.isCapture(m)) ++c.captures;
        if (root.givesCheck(m) != CheckType::NO_CHECK) ++c.checks;
    }
    const EvalTrace tr = evaluator.trace(root);
    c.hanging = tr.features[F_HANGING][0] + tr.features[F_HANGING][1];
    c.king_attack_units = std::max(tr.features[F_KING_ATTACK_UNITS][0], tr.features[F_KING_ATTACK_UNITS][1]);
    c.has_gap = result.lines.size() >= 2;
    c.best_gap_cp = c.has_gap ? normalized_cp(result.lines[0].score) - normalized_cp(result.lines[1].score) : 0;
    c.in_check = root.inCheck();
    c.score = complexity_score(c.legal_moves, c.captures, c.checks, c.in_check, c.hanging, c.king_attack_units,
                               c.best_gap_cp, c.has_gap);
    return c;
}

namespace {

// Searches with the neutral personality while alive (coaching is objective) and restores the searcher's own, with
// the analysis context of a styled engine (Searcher::begin_neutral).
class NeutralPersonality {
public:
    explicit NeutralPersonality(Searcher& s) : searcher_(s) { searcher_.begin_neutral(); }
    ~NeutralPersonality() { searcher_.end_neutral(); }
    NeutralPersonality(const NeutralPersonality&) = delete;
    NeutralPersonality& operator=(const NeutralPersonality&) = delete;
    NeutralPersonality(NeutralPersonality&&) = delete;
    NeutralPersonality& operator=(NeutralPersonality&&) = delete;

private:
    Searcher& searcher_;
};

// `pv` followed by the quiescence moves that lead from its end to a quiet leaf.
std::vector<Move> quiet_line(Searcher& searcher, const Board& root, const std::vector<Move>& pv) {
    Board b = root;
    for (const Move& m : pv) b.makeMove(m);
    std::vector<Move> line = pv;
    for (const Move& m : searcher.quiescence_line(b)) line.push_back(m);
    return line;
}

Board played_out(const Board& root, const std::vector<Move>& line) {
    Board b = root;
    for (const Move& m : line) b.makeMove(m);
    return b;
}

const char* side_name(const Board& b) { return b.sideToMove() == Color::WHITE ? "white" : "black"; }

void write_line(JsonWriter& w, const Evaluator& evaluator, const Board& root, const RootLine& line, bool traces,
                bool chess960) {
    w.begin_object().field("move", uci::moveToUci(line.move, chess960)).field("san", uci::moveToSan(root, line.move));
    write_score(w, line.score);
    w.field("normalized_cp", normalized_cp(line.score)).field("depth", line.depth);
    Board b = root;
    std::vector<std::string> san;
    w.key("pv").begin_array();
    for (const Move& m : line.pv) {
        w.value(uci::moveToUci(m, chess960));
        san.push_back(uci::moveToSan(b, m));
        b.makeMove(m);
    }
    w.end_array().key("pv_san").begin_array();
    for (const std::string& s : san) w.value(s);
    w.end_array();
    if (traces) {
        Board after = root;
        after.makeMove(line.move);
        w.key("static_trace").raw(evaluator.trace(after).to_json(after.getFen()));
        w.key("leaf_trace").raw(evaluator.trace(b).to_json(b.getFen()));
    }
    w.end_object();
}

void write_complexity(JsonWriter& w, const Complexity& c) {
    w.begin_object()
        .field("legal_moves", c.legal_moves)
        .field("captures", c.captures)
        .field("checks", c.checks)
        .field("in_check", c.in_check)
        .field("hanging", c.hanging)
        .field("king_attack_units", c.king_attack_units)
        .key("best_gap_cp");
    if (c.has_gap)
        w.value(c.best_gap_cp);
    else
        w.null();
    w.key("score").fixed4(c.score).end_object();
}

}  // namespace

void write_score(JsonWriter& w, int score) {
    if (is_mate_score(score)) {
        const int m = mate_in_moves(score);
        w.field("score_cp", m > 0 ? 10000 - m : -10000 - m).field("mate", m);
    } else {
        w.field("score_cp", display_cp(score)).key("mate").null();
    }
}

PositionAnalysis analyze_position(Searcher& searcher, const Board& root, const SearchLimits& limits) {
    PositionAnalysis a;
    a.root = root;
    a.result = searcher.search(root, limits);
    a.complexity = measure_complexity(searcher.evaluator(), root, a.result);
    return a;
}

std::optional<MoveAnalysis> analyze_move(Searcher& searcher, const Board& root, Move played,
                                         const SearchLimits& limits) {
    const auto started = std::chrono::steady_clock::now();
    MoveAnalysis a;
    a.root = root;
    a.played = played;
    Movelist legal;
    movegen::legalmoves(legal, root);
    a.legal_moves = legal.size();
    {
        const NeutralPersonality neutral(searcher);
        // With tables the best line keeps the tablebase result (ARCHITECTURE.md §6.4).
        SearchLimits ranked = limits;
        ranked.tb_root = true;
        a.result = searcher.search(root, ranked);
        if (a.result.lines.empty()) return std::nullopt;
        a.tb_ranked = searcher.root_tablebase(a.best_wdl);
        a.played_wdl = a.best_wdl;
        a.nodes = a.result.nodes;
        a.best = a.result.lines.front();
        a.played_line = a.best;
        if (a.best.move != played) {
            SearchLimits forced = ranked;
            forced.multipv = 1;
            forced.searchmoves = {played};
            const SearchResult fr = searcher.search(root, forced);
            (void)searcher.root_tablebase(a.played_wdl);
            a.nodes += fr.nodes;
            a.played_line = fr.lines.front();
            // A dedicated search can show that the played move is in fact the best.
            if (a.played_line.score > a.best.score) {
                a.best = a.played_line;
                a.best_wdl = a.played_wdl;
            }
        }
        a.is_best = a.best.move == played;
        a.best_moves = quiet_line(searcher, root, a.best.pv);
        a.played_moves = a.is_best ? a.best_moves : quiet_line(searcher, root, a.played_line.pv);
        // Step 4, the threat: last, in the same neutral scope (a second personality swap would clear the table).
        if (!root.inCheck()) {
            a.threat_root = root;
            a.threat_root.makeNullMove();
            SearchLimits tl = limits;
            tl.tb_root = false;  // the root after a pass is no position to rank by the tables
            tl.multipv = 1;
            tl.searchmoves.clear();
            tl.depth = limits.depth > 0 ? std::max(1, limits.depth - 2) : 0;
            tl.movetime = limits.movetime > 0 ? std::max<std::int64_t>(1, limits.movetime / 4) : 0;
            // The threat search must not train the histories with the opponent's moves of a position after a pass:
            // the next analysis of the game would order its moves differently.
            const Searcher::Histories saved = searcher.histories();
            const SearchResult tr = searcher.search(a.threat_root, tl);
            a.nodes += tr.nodes;
            if (!tr.lines.empty()) {
                a.has_threat = true;
                a.threat = tr.lines.front();
                a.threat_moves = quiet_line(searcher, a.threat_root, a.threat.pv);
                a.threat_motifs = detect_motifs(a.threat_root, a.threat_moves);
            }
            searcher.set_histories(saved);
        }
        a.time_ms =
            std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - started).count();
    }
    a.best_leaf = played_out(root, a.best_moves);
    a.played_leaf = played_out(root, a.played_moves);
    a.best_motifs = detect_motifs(root, a.best_moves);
    a.played_motifs = a.is_best ? a.best_motifs : detect_motifs(root, a.played_moves);
    const Evaluator& ev = searcher.evaluator();
    a.best_trace = ev.trace(a.best_leaf);
    a.played_trace = ev.trace(a.played_leaf);
    const int sigma = root.sideToMove() == Color::WHITE ? 1 : -1;
    a.delta_total = sigma * (a.played_trace.total - a.best_trace.total);
    for (std::size_t t = 0; t < a.delta_terms.size(); ++t)
        a.delta_terms[t] = sigma * (a.played_trace.cp[t] - a.best_trace.cp[t]);
    a.complexity = measure_complexity(ev, root, a.result);
    a.delta_cp = std::max(0, normalized_cp(a.best.score) - normalized_cp(a.played_line.score));
    return a;
}

Explanation explain_move(Searcher& searcher, const Board& root, Move user, const SearchLimits& limits) {
    Explanation e;
    e.root = root;
    e.user = user;
    Movelist legal;
    movegen::legalmoves(legal, root);
    e.legal_moves = legal.size();
    const NeutralPersonality neutral(searcher);
    const SearchResult best_res = searcher.search(root, limits);
    e.depth = best_res.depth;
    e.best = best_res.lines.front();
    if (e.best.move == user) {
        e.user_line = e.best;
    } else {
        SearchLimits ul = limits;
        ul.searchmoves = {user};
        e.user_line = searcher.search(root, ul).lines.front();
        // A deeper look at the user's move can reveal it is actually best.
        if (e.user_line.score > e.best.score) e.best = e.user_line;
    }
    e.is_best = e.best.move == user;
    e.delta_cp = std::max(0, normalized_cp(e.best.score) - normalized_cp(e.user_line.score));
    return e;
}

std::string position_analysis_json(const PositionAnalysis& a, const Evaluator& evaluator,
                                   const std::string& personality_name, bool traces, bool chess960) {
    JsonWriter w;
    w.begin_object()
        .field("fen", a.root.getFen())
        .field("side_to_move", side_name(a.root))
        .field("personality", personality_name)
        .field("depth", a.result.depth)
        .field("seldepth", a.result.seldepth)
        .field("nodes", a.result.nodes)
        .field("time_ms", a.result.time_ms)
        .key("complexity");
    write_complexity(w, a.complexity);
    w.key("root_trace").raw(evaluator.trace(a.root).to_json(a.root.getFen())).key("candidates").begin_array();
    for (const RootLine& line : a.result.lines) write_line(w, evaluator, a.root, line, traces, chess960);
    w.end_array().end_object();
    return w.str();
}

std::string move_analysis_json(const MoveAnalysis& a, const Evaluator& evaluator, bool chess960) {
    JsonWriter w;
    w.begin_object()
        .field("fen", a.root.getFen())
        .field("side_to_move", side_name(a.root))
        .field("move", uci::moveToUci(a.played, chess960))
        .field("depth", a.result.depth)
        .field("multipv", a.result.lines.size())
        .field("legal_moves", a.legal_moves)
        .field("nodes", a.nodes)
        .field("time_ms", a.time_ms)
        .field("is_best", a.is_best)
        .field("delta_cp", a.delta_cp)
        .key("best");
    write_line(w, evaluator, a.root, a.best, false, chess960);
    w.key("played");
    write_line(w, evaluator, a.root, a.played_line, false, chess960);
    w.key("candidates").begin_array();
    for (const RootLine& line : a.result.lines) write_line(w, evaluator, a.root, line, false, chess960);
    w.end_array().key("complexity");
    write_complexity(w, a.complexity);
    w.key("root_trace").raw(evaluator.trace(a.root).to_json(a.root.getFen()));
    w.key("best_leaf_trace").raw(a.best_trace.to_json(a.best_leaf.getFen()));
    w.key("played_leaf_trace").raw(a.played_trace.to_json(a.played_leaf.getFen()));
    w.key("delta_trace").begin_object().field("perspective", side_name(a.root)).field("total", a.delta_total);
    w.key("terms").begin_object();
    for (std::size_t t = 0; t < a.delta_terms.size(); ++t) w.field(TERM_NAMES[t], a.delta_terms[t]);
    w.end_object().end_object().key("motifs").begin_object().key("best");
    write_motifs(w, a.root, a.best_moves, a.best_motifs, chess960);
    w.key("played");
    write_motifs(w, a.root, a.played_moves, a.played_motifs, chess960);
    w.end_object().key("threat");
    if (!a.has_threat) {
        w.null();
    } else {
        w.begin_object()
            .field("move", uci::moveToUci(a.threat.move, chess960))
            .field("san", uci::moveToSan(a.threat_root, a.threat.move));
        write_score(w, a.threat.score);
        w.field("gain_cp", normalized_cp(a.best.score) + normalized_cp(a.threat.score)).key("pv").begin_array();
        for (const Move& m : a.threat.pv) w.value(uci::moveToUci(m, chess960));
        w.end_array().key("motifs");
        write_motifs(w, a.threat_root, a.threat_moves, a.threat_motifs, chess960);
        w.end_object();
    }
    w.key("tablebase");
    if (!a.tb_ranked) {
        w.null();
    } else {
        w.begin_object()
            .field("pieces", a.root.occ().count())
            .field("best", tb::wdl_name(a.best_wdl))
            .field("played", tb::wdl_name(a.played_wdl))
            .end_object();
    }
    w.end_object();
    return w.str();
}

std::string explanation_json(const Explanation& e, const Evaluator& evaluator, bool chess960) {
    JsonWriter w;
    w.begin_object()
        .field("fen", e.root.getFen())
        .field("side_to_move", side_name(e.root))
        .field("depth", e.depth)
        .field("legal_moves", e.legal_moves)
        .field("is_best", e.is_best)
        .field("delta_cp", e.delta_cp)
        .key("root_trace")
        .raw(evaluator.trace(e.root).to_json(e.root.getFen()))
        .key("best");
    write_line(w, evaluator, e.root, e.best, true, chess960);
    w.key("user");
    write_line(w, evaluator, e.root, e.user_line, true, chess960);
    w.end_object();
    return w.str();
}

}  // namespace regence
