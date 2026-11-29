#pragma once
// Principal Variation Search with quiescence, SEE, MVV-LVA, killer/history
// heuristics, null-move pruning, LMR, a transposition table and MultiPV.

#include <atomic>
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <vector>

#include <chess.hpp>

#include "evaluator.hpp"
#include "personality.hpp"
#include "tablebase.hpp"
#include "tt.hpp"

namespace regence {

inline constexpr int MAX_PLY = 128;
inline constexpr int INF_SCORE = 32000;
inline constexpr int MATE_SCORE = 31000;
inline constexpr int MATE_BOUND = MATE_SCORE - MAX_PLY;

[[nodiscard]] inline bool is_mate_score(int s) { return s >= MATE_BOUND || s <= -MATE_BOUND; }
// Tablebase wins and losses (ARCHITECTURE.md §4): TB_WIN − ply, a band just below the mate scores.
inline constexpr int TB_WIN = MATE_BOUND - 1;
inline constexpr int TB_BOUND = TB_WIN - MAX_PLY;
// Shown as cp ±(TB_DISPLAY − plies from TB_WIN): above any evaluation, below the ±(10000 − m) of a mate in m.
inline constexpr int TB_DISPLAY = 9000;

// A mate or tablebase score: heuristics that assume an evaluation-like score skip it.
[[nodiscard]] inline bool is_decisive(int s) { return s >= TB_BOUND || s <= -TB_BOUND; }
[[nodiscard]] inline bool is_tb_score(int s) { return is_decisive(s) && !is_mate_score(s); }
// Centipawns shown for a non-mate score (a tablebase score is mapped to ±(TB_DISPLAY − plies)).
[[nodiscard]] inline int display_cp(int s) {
    if (!is_tb_score(s)) return s;
    return s > 0 ? TB_DISPLAY - (TB_WIN - s) : -(TB_DISPLAY - (TB_WIN + s));
}
// Moves (not plies) to mate; positive when the side to move mates.
[[nodiscard]] inline int mate_in_moves(int s) { return s > 0 ? (MATE_SCORE - s + 1) / 2 : -(MATE_SCORE + s) / 2; }

struct SearchLimits {
    int depth = 0;              // 0 == unlimited (bounded by MAX_DEPTH)
    std::int64_t movetime = 0;  // ms
    std::uint64_t nodes = 0;    // 0 == unlimited
    std::int64_t wtime = -1, btime = -1, winc = 0, binc = 0;
    int movestogo = 0;
    bool infinite = false;
    // Pondering: no time limit until ponderhit(); the clock budget then starts at ponderhit.
    bool ponder = false;
    std::int64_t move_overhead = 0;  // ms subtracted from every time budget (GUI/network latency)
    int multipv = 1;
    std::vector<chess::Move> searchmoves;  // empty == all legal moves
    bool tablebases = true;                // probe Syzygy tables in the search (bench turns this off)
    bool tb_root = false;                  // rank the root moves with DTZ and keep the best ones (`go` only)
    int threads = 1;                       // Lazy SMP: the searcher plus threads − 1 helpers sharing its TT
};

struct RootLine {
    chess::Move move{};
    int score = 0;  // side-to-move POV
    int depth = 0;
    int seldepth = 0;
    std::vector<chess::Move> pv;
};

struct SearchResult {
    std::vector<RootLine> lines;  // ordered best first
    std::uint64_t nodes = 0;
    std::int64_t time_ms = 0;
    int depth = 0;
    int seldepth = 0;
    int hashfull = 0;
    int aspiration_researches = 0;  // windows widened after a fail-low/high
    std::uint64_t tbhits = 0;       // successful tablebase probes (root ranking included)
};

// Called after each completed iteration with the current MultiPV lines.
using InfoCallback = std::function<void(const SearchResult&)>;

// Switches for single search techniques (ARCHITECTURE.md §4, "Feature switches"); all on by default.
struct SearchFeatures {
    bool rfp = true;
    bool nmp = true;
    bool iir = true;
    bool se = true;
    bool lmp = true;
    bool futility = true;
    bool see_pruning = true;
    bool lmr = true;
    bool correction = true;
    bool aspiration = true;

    bool operator==(const SearchFeatures&) const = default;
};

class Searcher {
public:
    static constexpr int MAX_DEPTH = 64;
    static constexpr int ASPIRATION_DELTA = 25;
    static constexpr int ASPIRATION_MIN_DEPTH = 5;
    static constexpr int ASPIRATION_MAX_FAILS = 3;
    static constexpr int TM_MAX_STABILITY = 5;
    static constexpr int SE_MIN_DEPTH = 8;   // singular extensions (ARCHITECTURE.md §4)
    static constexpr int SE_MAX_DOUBLE = 6;  // double extensions allowed along one line

    static constexpr int MAX_THREADS = 64;

    // `hash_mb`: initial transposition-table size (set_hash changes it later).
    explicit Searcher(std::size_t hash_mb = 16);
    ~Searcher();
    Searcher(const Searcher&) = delete;
    Searcher& operator=(const Searcher&) = delete;

    void set_hash(std::size_t mb) {
        tt_->resize(mb);
        hash_mb_ = mb;
        analysis_.reset();
    }
    // Empties the TT and the histories and drops the analysis context.
    void clear();
    // The move-ordering and correction histories, for a search that must not train them (the threat search of
    // analyze_move, ARCHITECTURE.md §6.4): save before it, restore after it. Root level only (allocates).
    struct Histories {
        std::vector<std::int16_t> quiet, cont, capture, corr;
        std::vector<chess::Move> counter;
    };
    [[nodiscard]] Histories histories() const;
    void set_histories(const Histories& h);
    void set_features(const SearchFeatures& f) {
        features_ = f;
        for (auto& h : helpers_) h->set_features(f);
    }
    [[nodiscard]] const SearchFeatures& features() const { return features_; }
    // This searcher's evaluation (and its tunable parameters, ARCHITECTURE.md §10.2).
    [[nodiscard]] const Evaluator& evaluator() const { return evaluator_; }
    // New evaluation parameters; every cached score of the old ones is forgotten (TT, histories, pawn cache).
    // Called only while no search runs.
    void set_eval_params(const EvalParams& p) {
        evaluator_.set_params(p);
        clear();
        pawn_cache_.clear();
        for (auto& h : helpers_) {
            h->evaluator_.set_params(p);
            h->pawn_cache_.clear();
        }
    }
    void set_personality(const Personality& p) {
        // Cached scores depend on the score-relevant fields only: an equal swap keeps the TT and the histories.
        if (!personality_.same_search_scores(p)) tt_dirty_ = true;
        personality_ = p;
        for (auto& h : helpers_) h->set_personality(p);
    }
    [[nodiscard]] const Personality& personality() const { return personality_; }
    // The neutral searches of a coaching command (ARCHITECTURE.md §4): between begin_neutral() and end_neutral() the
    // searcher uses the neutral personality; when its own personality changes scores, it also swaps in a table and
    // histories of their own (the analysis context, allocated on first use with the size of Hash) instead of
    // clearing the engine's. Root level only (allocates), never nested.
    void begin_neutral();
    void end_neutral();
    // Largest piece count probed (SyzygyProbeLimit); the loaded tables may hold fewer.
    void set_tb_probe_limit(int pieces) {
        tb_probe_limit_ = pieces;
        for (auto& h : helpers_) h->tb_probe_limit_ = pieces;
    }
    [[nodiscard]] int tb_probe_limit() const { return tb_probe_limit_; }
    // Whether the last search ranked its root by the tables (SearchLimits::tb_root); `wdl` = the kept moves' result.
    [[nodiscard]] bool root_tablebase(tb::Wdl& wdl) const {
        if (root_tb_ranked_) wdl = root_tb_wdl_;
        return root_tb_ranked_;
    }

    SearchResult search(const chess::Board& board, const SearchLimits& limits, const InfoCallback& on_info = {});

    // Principal variation of a full-window quiescence search from `board`
    // (captures, promotions, check evasions) with the current personality:
    // the moves that lead to a quiet leaf. Empty when `board` is already quiet.
    std::vector<chess::Move> quiescence_line(const chess::Board& board);

    // Stop handling is owned by the caller: reset before launching a search so
    // that a `stop` arriving at any point after launch is never lost.
    void request_stop() { stop_.store(true, std::memory_order_relaxed); }
    // The opponent played the expected move: the clock now runs (safe to call from another thread).
    void ponderhit();
    [[nodiscard]] bool pondering() const { return pondering_.load(std::memory_order_acquire); }
    void reset_stop() { stop_.store(false, std::memory_order_relaxed); }

    // Static exchange evaluation of `move` (centipawns gained by the mover).
    static int see(const chess::Board& board, chess::Move move);

private:
    // A Lazy SMP helper: shares `tt` with its main searcher, which clears and ages the table.
    explicit Searcher(std::shared_ptr<TranspositionTable> tt);
    void ensure_helpers(int count);

    int negamax(int alpha, int beta, int depth, int ply, bool null_allowed);
    int qsearch(int alpha, int beta, int ply);
    void search_root(int depth, int alpha, int beta, const std::vector<chess::Move>& excluded, RootLine& out);

    int evaluate();
    int draw_score() const;
    void score_moves(const chess::Movelist& moves, int* scores, chess::Move tt_move, int ply) const;
    static chess::Move pick_next(chess::Movelist& moves, int* scores, int start);
    void update_pv(int ply, chess::Move m);
    void check_time();
    [[nodiscard]] std::int64_t elapsed_ms() const;
    [[nodiscard]] bool is_capture(chess::Move m) const;

    // A table and histories with their colour and dirty flag: the engine's own, or the analysis context.
    struct Context {
        explicit Context(std::size_t mb) : tt(mb) {}
        TranspositionTable tt;
        Histories histories;
        chess::Color color = chess::Color::WHITE;
        bool dirty = true;  // cleared before its first search
    };
    void swap_context();

    chess::Board board_;
    // Shared with the Lazy SMP helpers; swap_context() swaps its contents, so the helpers follow.
    std::shared_ptr<TranspositionTable> tt_;
    std::size_t hash_mb_;
    std::unique_ptr<Context> analysis_;
    Personality saved_personality_;  // the engine's own, during the neutral searches
    bool context_swapped_ = false;
    bool helper_ = false;
    std::vector<std::unique_ptr<Searcher>> helpers_;
    SearchFeatures features_;
    Evaluator evaluator_;
    PawnCache pawn_cache_;  // pure function of the pawn sets and the parameters: cleared by set_eval_params()
    Personality personality_;
    chess::Color root_color_ = chess::Color::WHITE;
    chess::Color tt_color_ = chess::Color::WHITE;
    bool tt_dirty_ = false;

    std::atomic<bool> stop_{false};
    std::atomic<bool> pondering_{false};
    bool can_stop_ = false;
    // steady_clock ticks of the search start; reset by ponderhit() from the protocol thread.
    std::atomic<std::chrono::steady_clock::rep> start_ticks_{0};
    std::int64_t soft_ms_ = 0, hard_ms_ = 0;
    std::uint64_t node_limit_ = 0;
    std::uint64_t nodes_ = 0;
    int seldepth_ = 0;
    int aspiration_researches_ = 0;

    // Tablebases (ARCHITECTURE.md §4): probe cardinality of the running search (0 = no probes) and its hits.
    int tb_probe_limit_ = 7;
    int tb_cardinality_ = 0;
    std::uint64_t tbhits_ = 0;
    void rank_root_by_tablebase();
    int root_tb_score_ = 0;  // tablebase value of the kept root moves
    tb::Wdl root_tb_wdl_ = tb::Wdl::Draw;
    bool root_tb_ranked_ = false;  // the root moves were ranked and filtered by the tables

    // Histories (ARCHITECTURE.md §4): values in [-HIST_LIMIT, HIST_LIMIT], kept there by the gravity update.
    static constexpr int HIST_LIMIT = 16384;
    static constexpr int PIECE_TO = 12 * 64;  // index of a move by its moving piece and target square
    void clear_histories();
    [[nodiscard]] int piece_to(chess::Move m) const;
    [[nodiscard]] int quiet_history(chess::Move m, int stm, int ply) const;
    [[nodiscard]] int capture_history(chess::Move m) const;
    void update_quiet(chess::Move m, int stm, int ply, int bonus);
    void update_capture(chess::Move m, int bonus);
    static void gravity(std::int16_t& h, int bonus);

    // Correction history (ARCHITECTURE.md §4): per side and pawn structure, the running average of
    // (search result − raw static eval), in 1/CORR_GRAIN cp; added to the static eval used for pruning.
    static constexpr int CORR_BITS = 14;
    static constexpr int CORR_GRAIN = 256;
    static constexpr int CORR_LIMIT = 64 * CORR_GRAIN;
    [[nodiscard]] std::size_t corr_index() const;
    [[nodiscard]] int corrected(int raw_eval, int stm) const;
    void update_correction(int stm, int raw_eval, int score, int depth);

    std::vector<chess::Move> root_moves_;
    std::vector<int> root_scores_;  // last known score per root move (ordering)
    chess::Move killers_[MAX_PLY + 4][2]{};
    std::int16_t history_[2][64][64]{};
    // cont_hist_[prev * PIECE_TO + cur]: prev = piece_to of the move 1 or 2 plies back, cur = this move.
    std::vector<std::int16_t> cont_hist_ = std::vector<std::int16_t>(std::size_t{PIECE_TO} * PIECE_TO);
    std::int16_t capture_hist_[PIECE_TO][6]{};
    chess::Move counter_[PIECE_TO]{};
    std::int16_t corr_[2][std::size_t{1} << CORR_BITS]{};
    // piece_to of the move made at each ply (from ply to ply + 1); -1 for a null move.
    int stack_move_[MAX_PLY + 4]{};
    // Static eval of the negamax node at each ply; -INF_SCORE when in check (or at the root).
    int eval_stack_[MAX_PLY + 4]{};
    // Move excluded from the node at each ply during a singular-extension verification search.
    chess::Move excluded_[MAX_PLY + 4]{};
    // Double extensions made on the line from the root to each ply.
    int double_ext_[MAX_PLY + 4]{};
    chess::Move pv_[MAX_PLY + 4][MAX_PLY + 4]{};
    int pv_len_[MAX_PLY + 4]{};
    int lmr_[MAX_DEPTH + 1][64]{};
};

}  // namespace regence
