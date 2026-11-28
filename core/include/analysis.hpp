#pragma once
// Coaching analyses as plain C++ functions returning structs (ARCHITECTURE.md §5.2, §6): `analyse`,
// `analyze_move` and the legacy `explain`. The command handlers in uci_analysis.cpp parse the request, run one of
// these on the worker thread and print the result with the matching *_json function. Root and I/O level only:
// the functions allocate.

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

#include <chess.hpp>

#include "eval_trace.hpp"
#include "evaluator.hpp"
#include "json_writer.hpp"
#include "motifs.hpp"
#include "search.hpp"

namespace regence {

// Bounded centipawn score used by the Boltzmann sampler (mates -> +-2000).
[[nodiscard]] int normalized_cp(int score);
// Position complexity C in [0, 1] (ARCHITECTURE.md §5.2).
[[nodiscard]] double complexity_score(int legal_moves, int captures, int checks, bool in_check, int hanging,
                                      int king_attack_units, int best_gap_cp, bool has_gap);

// The inputs of the complexity formula in the root position and its value.
struct Complexity {
    int legal_moves = 0;
    int captures = 0;
    int checks = 0;
    bool in_check = false;
    int hanging = 0;
    int king_attack_units = 0;
    bool has_gap = false;  // at least two candidate lines, so best_gap_cp is defined
    int best_gap_cp = 0;
    double score = 0.0;
};
[[nodiscard]] Complexity measure_complexity(const Evaluator& evaluator, const chess::Board& root,
                                            const SearchResult& result);

// `analyse`: a MultiPV search of the root with the current personality.
struct PositionAnalysis {
    chess::Board root;
    SearchResult result;
    Complexity complexity;
};
[[nodiscard]] PositionAnalysis analyze_position(Searcher& searcher, const chess::Board& root,
                                                const SearchLimits& limits);

// `analyze_move`: the best line, the played move's line and their quiet leaves, searched with the neutral
// personality (the searcher's own personality is restored before returning).
struct MoveAnalysis {
    chess::Board root;
    chess::Move played{};
    std::size_t legal_moves = 0;
    SearchResult result;  // the MultiPV search; its lines are the candidates
    RootLine best;        // the best line; the played line when its own search scored higher
    RootLine played_line;
    std::uint64_t nodes = 0;  // both searches
    std::int64_t time_ms = 0;
    bool is_best = false;
    int delta_cp = 0;  // max(0, normalized best - normalized played)
    chess::Board best_leaf;
    chess::Board played_leaf;
    // Each line as examined for motifs: the PV, then the quiescence moves that lead to its quiet leaf (§6.7).
    std::vector<chess::Move> best_moves;
    std::vector<chess::Move> played_moves;
    std::vector<Motif> best_motifs;
    std::vector<Motif> played_motifs;
    // The threat (§6.4): the opponent's best line if the mover could pass, from `threat_root` (the root after a
    // null move); has_threat is false in check or without a line.
    bool has_threat = false;
    chess::Board threat_root;
    RootLine threat;
    std::vector<chess::Move> threat_moves;  // the threat's PV and its quiescence extension
    std::vector<Motif> threat_motifs;
    EvalTrace best_trace;
    EvalTrace played_trace;
    // played_leaf_trace - best_leaf_trace from the side to move's point of view, per term and in total.
    std::array<int, TERM_NB> delta_terms{};
    int delta_total = 0;
    Complexity complexity;
    // The Syzygy result with best play and after the played move (§6.4), when the root was ranked by the tables.
    bool tb_ranked = false;
    tb::Wdl best_wdl = tb::Wdl::Draw;
    tb::Wdl played_wdl = tb::Wdl::Draw;
};
// std::nullopt when the search produced no line (no legal move is checked by the caller).
[[nodiscard]] std::optional<MoveAnalysis> analyze_move(Searcher& searcher, const chess::Board& root, chess::Move played,
                                                       const SearchLimits& limits);

// `explain` (legacy): the best line and the user's line, neutral personality.
struct Explanation {
    chess::Board root;
    chess::Move user{};
    std::size_t legal_moves = 0;
    int depth = 0;
    RootLine best;
    RootLine user_line;
    bool is_best = false;
    int delta_cp = 0;
};
[[nodiscard]] Explanation explain_move(Searcher& searcher, const chess::Board& root, chess::Move user,
                                       const SearchLimits& limits);

// JSON documents of the replies (without the keyword). `chess960` selects the UCI spelling of castling moves.
[[nodiscard]] std::string position_analysis_json(const PositionAnalysis& a, const Evaluator& evaluator,
                                                 const std::string& personality_name, bool traces, bool chess960);
[[nodiscard]] std::string move_analysis_json(const MoveAnalysis& a, const Evaluator& evaluator, bool chess960);
[[nodiscard]] std::string explanation_json(const Explanation& e, const Evaluator& evaluator, bool chess960);

// The members "score_cp" and "mate" of a score (mates as +-(10000 - n) and n moves; otherwise mate is null).
void write_score(JsonWriter& w, int score);

}  // namespace regence
