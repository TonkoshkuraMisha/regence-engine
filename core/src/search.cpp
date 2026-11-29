#include "search.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstring>
#include <memory>
#include <numeric>
#include <thread>
#include <utility>

#include "evaluator.hpp"

namespace regence {

using namespace chess;
using U64 = std::uint64_t;

namespace {

constexpr int TT_MOVE_SCORE = 10'000'000;
constexpr int GOOD_CAPTURE_SCORE = 2'000'000;
constexpr int PROMOTION_SCORE = 1'900'000;
constexpr int KILLER0_SCORE = 900'000;
constexpr int KILLER1_SCORE = 800'000;
constexpr int COUNTER_SCORE = 700'000;
constexpr int BAD_CAPTURE_SCORE = -2'000'000;

// History bonus for a cutoff at `depth` (ARCHITECTURE.md §4).
int history_bonus(int depth) { return std::min(16 * depth * depth + 32 * depth + 16, 1200); }

// Mate and tablebase scores count from the node, not from the root.
int score_to_tt(int s, int ply) {
    if (s >= TB_BOUND) return s + ply;
    if (s <= -TB_BOUND) return s - ply;
    return s;
}

int score_from_tt(int s, int ply) {
    if (s >= TB_BOUND) return s - ply;
    if (s <= -TB_BOUND) return s + ply;
    return s;
}

inline PieceType type_of(int pt) { return PieceType(static_cast<PieceType::underlying>(pt)); }

U64 attackers_to(const Board& b, Square sq, U64 occ) {
    const Bitboard o(occ);
    const U64 bishops = (b.pieces(PieceType::BISHOP) | b.pieces(PieceType::QUEEN)).getBits();
    const U64 rooks = (b.pieces(PieceType::ROOK) | b.pieces(PieceType::QUEEN)).getBits();
    return (attacks::pawn(Color::WHITE, sq) & b.pieces(PieceType::PAWN, Color::BLACK)).getBits() |
           (attacks::pawn(Color::BLACK, sq) & b.pieces(PieceType::PAWN, Color::WHITE)).getBits() |
           (attacks::knight(sq) & b.pieces(PieceType::KNIGHT)).getBits() |
           (attacks::king(sq) & b.pieces(PieceType::KING)).getBits() | (attacks::bishop(sq, o).getBits() & bishops) |
           (attacks::rook(sq, o).getBits() & rooks);
}

}  // namespace

Searcher::Searcher(std::size_t hash_mb) : Searcher(std::make_shared<TranspositionTable>(hash_mb)) {
    hash_mb_ = hash_mb;
    helper_ = false;
}

Searcher::Searcher(std::shared_ptr<TranspositionTable> tt) : tt_(std::move(tt)), hash_mb_(0), helper_(true) {
    for (int d = 1; d <= MAX_DEPTH; ++d)
        for (int m = 1; m < 64; ++m)
            lmr_[d][m] =
                static_cast<int>(0.75 + std::log(static_cast<double>(d)) * std::log(static_cast<double>(m)) / 2.25);
}

Searcher::~Searcher() = default;

void Searcher::clear() {
    tt_->clear();
    analysis_.reset();
    clear_histories();
    for (auto& k : killers_) k[0] = k[1] = Move(Move::NO_MOVE);
    for (auto& h : helpers_) h->clear_histories();
}

void Searcher::ensure_helpers(int count) {
    while (static_cast<int>(helpers_.size()) < count) {
        auto h = std::unique_ptr<Searcher>(new Searcher(tt_));
        h->set_personality(personality_);
        h->set_features(features_);
        helpers_.push_back(std::move(h));
    }
}

void Searcher::clear_histories() {
    std::memset(history_, 0, sizeof(history_));
    std::fill(cont_hist_.begin(), cont_hist_.end(), std::int16_t{0});
    std::memset(capture_hist_, 0, sizeof(capture_hist_));
    for (Move& m : counter_) m = Move(Move::NO_MOVE);
    std::memset(corr_, 0, sizeof(corr_));
}

void Searcher::begin_neutral() {
    saved_personality_ = personality_;
    context_swapped_ = !personality_.same_search_scores(Personality{});
    if (context_swapped_) {
        if (!analysis_) {
            analysis_ = std::make_unique<Context>(hash_mb_);
            analysis_->histories = histories();  // right sizes; the dirty flag clears them before the first search
        }
        swap_context();
    }
    personality_ = Personality{};  // the context in use belongs to the neutral scores: nothing to invalidate
}

void Searcher::end_neutral() {
    if (context_swapped_) swap_context();
    context_swapped_ = false;
    personality_ = saved_personality_;
}

void Searcher::swap_context() {
    std::swap(*tt_, analysis_->tt);  // the contents: the helpers keep sharing *tt_
    Histories own = histories();
    set_histories(analysis_->histories);
    analysis_->histories = std::move(own);
    std::swap(tt_color_, analysis_->color);
    std::swap(tt_dirty_, analysis_->dirty);
}

Searcher::Histories Searcher::histories() const {
    Histories h;
    h.quiet.resize(sizeof(history_) / sizeof(std::int16_t));
    std::memcpy(h.quiet.data(), history_, sizeof(history_));
    h.cont = cont_hist_;
    h.capture.resize(sizeof(capture_hist_) / sizeof(std::int16_t));
    std::memcpy(h.capture.data(), capture_hist_, sizeof(capture_hist_));
    h.corr.resize(sizeof(corr_) / sizeof(std::int16_t));
    std::memcpy(h.corr.data(), corr_, sizeof(corr_));
    h.counter.assign(std::begin(counter_), std::end(counter_));
    return h;
}

void Searcher::set_histories(const Histories& h) {
    std::memcpy(history_, h.quiet.data(), sizeof(history_));
    cont_hist_ = h.cont;
    std::memcpy(capture_hist_, h.capture.data(), sizeof(capture_hist_));
    std::memcpy(corr_, h.corr.data(), sizeof(corr_));
    std::copy(h.counter.begin(), h.counter.end(), std::begin(counter_));
}

std::size_t Searcher::corr_index() const {
    const U64 white = board_.pieces(PieceType::PAWN, Color::WHITE).getBits();
    const U64 black = board_.pieces(PieceType::PAWN, Color::BLACK).getBits();
    const U64 h = white * 0x9E3779B97F4A7C15ULL ^ black * 0xC2B2AE3D27D4EB4FULL;
    return static_cast<std::size_t>(h >> (64 - CORR_BITS));
}

int Searcher::corrected(int raw_eval, int stm) const {
    const int s = raw_eval + corr_[stm][corr_index()] / CORR_GRAIN;
    return std::clamp(s, -TB_BOUND + 1, TB_BOUND - 1);
}

void Searcher::update_correction(int stm, int raw_eval, int score, int depth) {
    std::int16_t& c = corr_[stm][corr_index()];
    const int target = std::clamp((score - raw_eval) * CORR_GRAIN, -CORR_LIMIT, CORR_LIMIT);
    const int weight = std::min(depth + 1, 16);
    c = static_cast<std::int16_t>((c * (CORR_GRAIN - weight) + target * weight) / CORR_GRAIN);
}

int Searcher::piece_to(Move m) const { return static_cast<int>(board_.at(m.from())) * 64 + m.to().index(); }

int Searcher::quiet_history(Move m, int stm, int ply) const {
    int h = history_[stm][m.from().index()][m.to().index()];
    const auto cur = static_cast<std::size_t>(piece_to(m));
    for (int back = 1; back <= 2 && back <= ply; ++back) {
        const int prev = stack_move_[ply - back];
        if (prev >= 0) h += cont_hist_[static_cast<std::size_t>(prev) * PIECE_TO + cur];
    }
    return h;
}

int Searcher::capture_history(Move m) const {
    const int captured = m.typeOf() == Move::ENPASSANT ? 0 : static_cast<int>(board_.at<PieceType>(m.to()));
    return capture_hist_[piece_to(m)][captured];
}

void Searcher::gravity(std::int16_t& h, int bonus) {
    h = static_cast<std::int16_t>(h + bonus - h * std::abs(bonus) / HIST_LIMIT);
}

void Searcher::update_quiet(Move m, int stm, int ply, int bonus) {
    gravity(history_[stm][m.from().index()][m.to().index()], bonus);
    const auto cur = static_cast<std::size_t>(piece_to(m));
    for (int back = 1; back <= 2 && back <= ply; ++back) {
        const int prev = stack_move_[ply - back];
        if (prev >= 0) gravity(cont_hist_[static_cast<std::size_t>(prev) * PIECE_TO + cur], bonus);
    }
}

void Searcher::update_capture(Move m, int bonus) {
    const int captured = m.typeOf() == Move::ENPASSANT ? 0 : static_cast<int>(board_.at<PieceType>(m.to()));
    gravity(capture_hist_[piece_to(m)][captured], bonus);
}

int Searcher::evaluate() { return evaluator_.evaluate(board_, personality_, root_color_, pawn_cache_); }

int Searcher::draw_score() const {
    // Contempt: the engine dislikes draws by `contempt` centipawns.
    return board_.sideToMove() == root_color_ ? -personality_.contempt : personality_.contempt;
}

bool Searcher::is_capture(Move m) const { return board_.isCapture(m); }

std::int64_t Searcher::elapsed_ms() const {
    const std::chrono::steady_clock::duration since(std::chrono::steady_clock::now().time_since_epoch().count() -
                                                    start_ticks_.load(std::memory_order_acquire));
    return std::chrono::duration_cast<std::chrono::milliseconds>(since).count();
}

void Searcher::ponderhit() {
    start_ticks_.store(std::chrono::steady_clock::now().time_since_epoch().count(), std::memory_order_release);
    pondering_.store(false, std::memory_order_release);
}

void Searcher::check_time() {
    if (!can_stop_ || pondering_.load(std::memory_order_acquire)) return;
    if ((hard_ms_ > 0 && elapsed_ms() >= hard_ms_) || (node_limit_ > 0 && nodes_ >= node_limit_))
        stop_.store(true, std::memory_order_relaxed);
}

void Searcher::update_pv(int ply, Move m) {
    pv_[ply][0] = m;
    const int child = pv_len_[ply + 1];
    for (int i = 0; i < child; ++i) pv_[ply][i + 1] = pv_[ply + 1][i];
    pv_len_[ply] = child + 1;
}

int Searcher::see(const Board& b, Move m) {
    if (m.typeOf() == Move::CASTLING) return 0;
    const Square from = m.from(), to = m.to();
    int gain[40];
    int d = 0;

    const int captured = m.typeOf() == Move::ENPASSANT ? Evaluator::see_value(PieceType::PAWN)
                                                       : Evaluator::see_value(b.at<PieceType>(to));
    int cur = Evaluator::see_value(b.at<PieceType>(from));
    gain[0] = captured;
    if (m.typeOf() == Move::PROMOTION) {
        gain[0] += Evaluator::see_value(m.promotionType()) - Evaluator::see_value(PieceType::PAWN);
        cur = Evaluator::see_value(m.promotionType());
    }

    U64 occ = b.occ().getBits() ^ (1ULL << from.index());
    if (m.typeOf() == Move::ENPASSANT) occ ^= 1ULL << ((from.index() & ~7) | (to.index() & 7));

    const U64 bishops = (b.pieces(PieceType::BISHOP) | b.pieces(PieceType::QUEEN)).getBits();
    const U64 rooks = (b.pieces(PieceType::ROOK) | b.pieces(PieceType::QUEEN)).getBits();
    U64 attackers = attackers_to(b, to, occ) & occ;
    Color side = ~b.sideToMove();

    while (d < 38) {
        const U64 mine = attackers & b.us(side).getBits();
        if (!mine) break;
        int pt = 0;
        U64 pbb = 0;
        for (pt = 0; pt <= 5; ++pt) {
            pbb = mine & b.pieces(type_of(pt), side).getBits();
            if (pbb) break;
        }
        // The king may only recapture when the square is no longer defended.
        if (pt == 5 && (attackers & b.us(~side).getBits())) break;
        ++d;
        gain[d] = cur - gain[d - 1];
        if (std::max(-gain[d - 1], gain[d]) < 0) {
            --d;  // pruned: this capture is not made, so its speculative gain is discarded
            break;
        }
        occ ^= pbb & (~pbb + 1);  // remove the least valuable attacker
        cur = Evaluator::see_value(type_of(pt));
        const Bitboard o(occ);
        attackers |= (attacks::bishop(to, o).getBits() & bishops) | (attacks::rook(to, o).getBits() & rooks);
        attackers &= occ;
        side = ~side;
    }
    while (d > 0) {
        gain[d - 1] = -std::max(-gain[d - 1], gain[d]);
        --d;
    }
    return gain[0];
}

void Searcher::score_moves(const Movelist& moves, int* scores, Move tt_move, int ply) const {
    const int stm = board_.sideToMove() == Color::WHITE ? 0 : 1;
    for (int i = 0; i < static_cast<int>(moves.size()); ++i) {
        const Move m = moves[i];
        if (m == tt_move) {
            scores[i] = TT_MOVE_SCORE;
        } else if (board_.isCapture(m)) {
            const int victim = m.typeOf() == Move::ENPASSANT ? 0 : static_cast<int>(board_.at<PieceType>(m.to()));
            const int key = Evaluator::see_value(type_of(victim)) * 16 + capture_history(m) / 8;
            scores[i] = (see(board_, m) >= 0 ? GOOD_CAPTURE_SCORE : BAD_CAPTURE_SCORE) + key;
        } else if (m.typeOf() == Move::PROMOTION) {
            scores[i] = PROMOTION_SCORE + Evaluator::see_value(m.promotionType());
        } else if (m == killers_[ply][0]) {
            scores[i] = KILLER0_SCORE;
        } else if (m == killers_[ply][1]) {
            scores[i] = KILLER1_SCORE;
        } else if (ply >= 1 && stack_move_[ply - 1] >= 0 && m == counter_[stack_move_[ply - 1]]) {
            scores[i] = COUNTER_SCORE;
        } else {
            scores[i] = quiet_history(m, stm, ply);
        }
    }
}

Move Searcher::pick_next(Movelist& moves, int* scores, int start) {
    int best = start;
    for (int i = start + 1; i < static_cast<int>(moves.size()); ++i)
        if (scores[i] > scores[best]) best = i;
    if (best != start) {
        std::swap(moves[start], moves[best]);
        std::swap(scores[start], scores[best]);
    }
    return moves[start];
}

int Searcher::qsearch(int alpha, int beta, int ply) {
    pv_len_[ply] = 0;
    if ((nodes_ & 1023) == 0) check_time();
    if (can_stop_ && stop_.load(std::memory_order_relaxed)) return 0;
    ++nodes_;
    seldepth_ = std::max(seldepth_, ply);
    if (ply >= MAX_PLY) return evaluate();

    const bool pv_node = beta - alpha > 1;
    const U64 key = board_.hash();
    TTEntry e;
    const bool hit = tt_->probe(key, e);
    if (hit && !pv_node) {
        const int s = score_from_tt(e.score, ply);
        if (e.bound == BOUND_EXACT || (e.bound == BOUND_LOWER && s >= beta) || (e.bound == BOUND_UPPER && s <= alpha))
            return s;
    }

    const bool in_check = board_.inCheck();
    int best = -INF_SCORE;
    int stand_pat = -INF_SCORE;
    if (!in_check) {
        stand_pat = evaluate();
        if (stand_pat >= beta) return stand_pat;
        alpha = std::max(alpha, stand_pat);
        best = stand_pat;
    }

    Movelist moves;
    if (in_check)
        movegen::legalmoves(moves, board_);
    else
        movegen::legalmoves<movegen::MoveGenType::CAPTURE>(moves, board_);
    if (in_check && moves.empty()) return -MATE_SCORE + ply;

    int scores[constants::MAX_MOVES];
    score_moves(moves, scores, hit ? Move(e.move) : Move(Move::NO_MOVE), std::min(ply, MAX_PLY));

    const int orig_alpha = alpha;
    Move best_move(Move::NO_MOVE);
    for (int i = 0; i < static_cast<int>(moves.size()); ++i) {
        const Move m = pick_next(moves, scores, i);
        if (!in_check) {
            // SEE < 0 (the TT move scores TT_MOVE_SCORE, far above this bound, so it is never skipped).
            if (scores[i] < GOOD_CAPTURE_SCORE - 1'000'000) continue;
            if (m.typeOf() != Move::PROMOTION) {
                const int victim = m.typeOf() == Move::ENPASSANT ? Evaluator::see_value(PieceType::PAWN)
                                                                 : Evaluator::see_value(board_.at<PieceType>(m.to()));
                if (stand_pat + victim + 200 < alpha) continue;  // delta pruning
            }
        }
        stack_move_[ply] = piece_to(m);
        board_.makeMove(m);
        const int score = -qsearch(-beta, -alpha, ply + 1);
        board_.unmakeMove(m);
        if (can_stop_ && stop_.load(std::memory_order_relaxed)) return 0;
        if (score > best) {
            best = score;
            if (score > alpha) {
                alpha = score;
                best_move = m;
                update_pv(ply, m);
                if (score >= beta) break;
            }
        }
    }

    const Bound bound = best >= beta ? BOUND_LOWER : (alpha > orig_alpha ? BOUND_EXACT : BOUND_UPPER);
    tt_->store(key, 0, score_to_tt(best, ply), bound, best_move.move());
    return best;
}

int Searcher::negamax(int alpha, int beta, int depth, int ply, bool null_allowed) {
    pv_len_[ply] = 0;
    if ((nodes_ & 1023) == 0) check_time();
    if (can_stop_ && stop_.load(std::memory_order_relaxed)) return 0;
    if (ply >= MAX_PLY) return evaluate();

    if (board_.isHalfMoveDraw() || board_.isRepetition(1) || board_.isInsufficientMaterial()) return draw_score();

    // Mate distance pruning.
    alpha = std::max(alpha, -MATE_SCORE + ply);
    beta = std::min(beta, MATE_SCORE - ply - 1);
    if (alpha >= beta) return alpha;

    const bool in_check = board_.inCheck();
    if (in_check) ++depth;
    if (depth <= 0) return qsearch(alpha, beta, ply);

    ++nodes_;
    seldepth_ = std::max(seldepth_, ply);
    const bool pv_node = beta - alpha > 1;

    const U64 key = board_.hash();
    TTEntry e;
    const bool hit = tt_->probe(key, e);
    const Move tt_move = hit ? Move(e.move) : Move(Move::NO_MOVE);
    // A singular verification search re-enters this node without its TT move: no TT cutoff, pruning or store.
    const Move excluded = excluded_[ply];
    const bool verifying = excluded.move() != Move::NO_MOVE;
    if (hit && !pv_node && !verifying && e.depth >= depth) {
        const int s = score_from_tt(e.score, ply);
        if (e.bound == BOUND_EXACT || (e.bound == BOUND_LOWER && s >= beta) || (e.bound == BOUND_UPPER && s <= alpha))
            return s;
    }

    // Tablebase probe (ARCHITECTURE.md §4): WDL right after a zeroing move, without castling rights.
    int tb_floor = -INF_SCORE, tb_cap = INF_SCORE;
    if (tb_cardinality_ > 0 && !verifying && board_.halfMoveClock() == 0 && board_.castlingRights().isEmpty() &&
        board_.occ().count() <= tb_cardinality_) {
        tb::Wdl wdl = tb::Wdl::Draw;
        if (tb::probe_wdl(board_, wdl)) {
            ++tbhits_;
            const int s = wdl == tb::Wdl::Win ? TB_WIN - ply : wdl == tb::Wdl::Loss ? -TB_WIN + ply : draw_score();
            const Bound b = wdl == tb::Wdl::Win ? BOUND_LOWER : wdl == tb::Wdl::Loss ? BOUND_UPPER : BOUND_EXACT;
            if (b == BOUND_EXACT || (b == BOUND_LOWER && s >= beta) || (b == BOUND_UPPER && s <= alpha)) {
                tt_->store(key, std::min(depth + 6, MAX_DEPTH - 1), score_to_tt(s, ply), b, Move::NO_MOVE);
                return s;
            }
            if (pv_node) {
                if (b == BOUND_LOWER) {
                    tb_floor = s;
                    alpha = std::max(alpha, s);
                } else {
                    tb_cap = s;
                }
            }
        }
    }

    // Internal iterative reduction: without a TT move this node is searched one ply shallower.
    if (features_.iir && depth >= 4 && tt_move.move() == Move::NO_MOVE) --depth;

    const int stm = board_.sideToMove() == Color::WHITE ? 0 : 1;
    const int raw_eval = in_check ? -INF_SCORE : evaluate();
    const int static_eval = in_check ? -INF_SCORE : corrected(raw_eval, stm);
    eval_stack_[ply] = static_eval;
    // Improving: the static eval is higher than at our previous turn (4 plies back when 2 back was in check).
    bool improving = false;
    if (!in_check) {
        if (ply >= 2 && eval_stack_[ply - 2] != -INF_SCORE)
            improving = static_eval > eval_stack_[ply - 2];
        else if (ply >= 4 && eval_stack_[ply - 4] != -INF_SCORE)
            improving = static_eval > eval_stack_[ply - 4];
        else
            improving = true;
    }

    if (!pv_node && !in_check && !verifying) {
        // Reverse futility pruning.
        if (features_.rfp && depth <= 6 && !is_decisive(beta) &&
            static_eval - 80 * (depth - (improving ? 1 : 0)) >= beta)
            return static_eval;

        // Null-move pruning.
        if (features_.nmp && null_allowed && depth >= 3 && static_eval >= beta &&
            board_.hasNonPawnMaterial(board_.sideToMove())) {
            const int r = 3 + depth / 6;
            stack_move_[ply] = -1;
            board_.makeNullMove();
            const int s = -negamax(-beta, -beta + 1, depth - 1 - r, ply + 1, false);
            board_.unmakeNullMove();
            if (can_stop_ && stop_.load(std::memory_order_relaxed)) return 0;
            if (s >= beta) return is_decisive(s) ? beta : s;
        }
    }

    Movelist moves;
    movegen::legalmoves(moves, board_);
    if (moves.empty()) return in_check ? -MATE_SCORE + ply : draw_score();

    int scores[constants::MAX_MOVES];
    score_moves(moves, scores, tt_move, ply);

    // Singular extension: the TT move is extended when every other move fails low against a margin
    // below its TT score in a reduced search; multi-cut and a negative extension otherwise.
    int tt_ext = 0;
    if (features_.se && !verifying && depth >= SE_MIN_DEPTH && hit && tt_move.move() != Move::NO_MOVE &&
        e.depth >= depth - 3 && (e.bound == BOUND_LOWER || e.bound == BOUND_EXACT)) {
        const int tt_score = score_from_tt(e.score, ply);
        if (!is_decisive(tt_score)) {
            const int singular_beta = tt_score - 2 * depth;
            excluded_[ply] = tt_move;
            const int s = negamax(singular_beta - 1, singular_beta, (depth - 1) / 2, ply, false);
            excluded_[ply] = Move(Move::NO_MOVE);
            if (can_stop_ && stop_.load(std::memory_order_relaxed)) return 0;
            if (s < singular_beta) {
                tt_ext = !pv_node && s < singular_beta - 20 && double_ext_[ply] < SE_MAX_DOUBLE ? 2 : 1;
            } else if (!pv_node && singular_beta >= beta) {
                return singular_beta;
            } else if (tt_score >= beta) {
                tt_ext = -1;
            }
        }
    }

    const int orig_alpha = alpha;
    int best = -INF_SCORE;
    Move best_move(Move::NO_MOVE);
    Move quiets[64];
    int quiet_count = 0;
    Move captures[32];
    int capture_count = 0;
    int searched = 0;

    for (int i = 0; i < static_cast<int>(moves.size()); ++i) {
        const Move m = pick_next(moves, scores, i);
        if (m == excluded) continue;
        const bool capture = board_.isCapture(m);
        const bool quiet = !capture && m.typeOf() != Move::PROMOTION;

        if (searched > 0 && best > -MATE_BOUND) {
            if (!pv_node && !in_check && quiet) {
                // Late move pruning of quiet moves near the leaves.
                if (features_.lmp && depth <= 3 && searched >= (improving ? 4 + 2 * depth * depth : 2 + depth * depth))
                    continue;
                // Futility pruning: a quiet move that does not give check cannot lift the static eval to alpha.
                if (features_.futility && depth <= 6 && static_eval + 120 + 100 * depth <= alpha &&
                    board_.givesCheck(m) == CheckType::NO_CHECK)
                    continue;
            }
            // SEE pruning: losing captures, and quiet moves that put a piece en prise.
            if (features_.see_pruning && depth <= 8) {
                if (quiet && see(board_, m) < -30 * depth * depth) continue;
                if (capture && scores[i] < 0 && see(board_, m) < -100 * depth) continue;
            }
        }

        const int hist = quiet ? quiet_history(m, stm, ply) : 0;
        stack_move_[ply] = piece_to(m);
        board_.makeMove(m);
        const bool gives_check = board_.inCheck();
        const int ext = m == tt_move ? tt_ext : 0;
        const int new_depth = depth - 1 + ext;
        double_ext_[ply + 1] = double_ext_[ply] + (ext == 2 ? 1 : 0);
        int score;
        if (searched == 0) {
            score = -negamax(-beta, -alpha, new_depth, ply + 1, true);
        } else {
            int r = 0;
            if (features_.lmr && depth >= 3 && searched >= 3 && quiet && !in_check && !gives_check) {
                r = lmr_[std::min(depth, MAX_DEPTH)][std::min(searched, 63)];
                if (pv_node) --r;
                if (m == killers_[ply][0] || m == killers_[ply][1]) --r;
                if (!improving) ++r;
                r -= hist / 8192;
                r = std::clamp(r, 0, std::max(0, new_depth - 1));
            }
            score = -negamax(-alpha - 1, -alpha, new_depth - r, ply + 1, true);
            if (score > alpha && r > 0) score = -negamax(-alpha - 1, -alpha, new_depth, ply + 1, true);
            if (score > alpha && score < beta) score = -negamax(-beta, -alpha, new_depth, ply + 1, true);
        }
        board_.unmakeMove(m);
        if (can_stop_ && stop_.load(std::memory_order_relaxed)) return 0;
        ++searched;

        if (score > best) {
            best = score;
            if (score > alpha) {
                alpha = score;
                best_move = m;
                update_pv(ply, m);
                if (score >= beta) {
                    const int bonus = history_bonus(depth);
                    if (quiet) {
                        if (killers_[ply][0] != m) {
                            killers_[ply][1] = killers_[ply][0];
                            killers_[ply][0] = m;
                        }
                        if (ply >= 1 && stack_move_[ply - 1] >= 0) counter_[stack_move_[ply - 1]] = m;
                        update_quiet(m, stm, ply, bonus);
                        for (int q = 0; q < quiet_count; ++q) update_quiet(quiets[q], stm, ply, -bonus);
                    } else if (capture) {
                        update_capture(m, bonus);
                    }
                    for (int c = 0; c < capture_count; ++c) update_capture(captures[c], -bonus);
                    break;
                }
            }
        }
        if (quiet && quiet_count < 64) quiets[quiet_count++] = m;
        if (capture && capture_count < 32) captures[capture_count++] = m;
    }

    if (verifying) return best;
    Bound bound = best >= beta ? BOUND_LOWER : (alpha > orig_alpha ? BOUND_EXACT : BOUND_UPPER);
    // A PV node inside the tables: the result is at least a tablebase win, at most a tablebase loss.
    if (tb_floor > -INF_SCORE && best <= tb_floor) {
        best = tb_floor;
        bound = BOUND_LOWER;
    } else if (tb_cap < INF_SCORE && best >= tb_cap) {
        best = tb_cap;
        bound = BOUND_UPPER;
    }
    tt_->store(key, depth, score_to_tt(best, ply), bound, best_move.move());
    // Correction history learns from quiet results that bound the static eval on the informative side.
    const bool quiet_best =
        best_move.move() == Move::NO_MOVE || (!board_.isCapture(best_move) && best_move.typeOf() != Move::PROMOTION);
    if (features_.correction && !in_check && quiet_best && !is_decisive(best) &&
        !(bound == BOUND_LOWER && best <= static_eval) && !(bound == BOUND_UPPER && best >= static_eval))
        update_correction(stm, raw_eval, best, depth);
    return best;
}

void Searcher::search_root(int depth, int alpha, int beta, const std::vector<Move>& excluded, RootLine& out) {
    int best = -INF_SCORE;
    Move best_move(Move::NO_MOVE);
    pv_len_[0] = 0;
    int searched = 0;

    for (std::size_t i = 0; i < root_moves_.size(); ++i) {
        const Move m = root_moves_[i];
        if (std::find(excluded.begin(), excluded.end(), m) != excluded.end()) continue;

        stack_move_[0] = piece_to(m);
        double_ext_[1] = 0;
        eval_stack_[0] =
            -INF_SCORE;  // the root has no static eval: its children compare with ply 4 or count as improving
        board_.makeMove(m);
        ++nodes_;
        int score;
        if (searched == 0) {
            score = -negamax(-beta, -alpha, depth - 1, 1, true);
        } else {
            score = -negamax(-alpha - 1, -alpha, depth - 1, 1, true);
            if (score > alpha && !(can_stop_ && stop_.load(std::memory_order_relaxed)))
                score = -negamax(-beta, -alpha, depth - 1, 1, true);
        }
        board_.unmakeMove(m);
        if (can_stop_ && stop_.load(std::memory_order_relaxed)) return;
        ++searched;
        root_scores_[i] = score;

        if (score > best) {
            best = score;
            best_move = m;
            update_pv(0, m);
            if (score > alpha) alpha = score;
            if (score >= beta) break;  // aspiration fail-high: the caller widens and re-searches
        }
    }

    out.move = best_move;
    out.score = best;
    out.pv.assign(pv_[0], pv_[0] + pv_len_[0]);
}

std::vector<Move> Searcher::quiescence_line(const Board& board) {
    board_ = board;
    root_color_ = board.sideToMove();
    can_stop_ = false;  // a short, bounded search: never interrupted
    nodes_ = 0;
    seldepth_ = 0;
    soft_ms_ = hard_ms_ = 0;
    node_limit_ = 0;
    start_ticks_.store(std::chrono::steady_clock::now().time_since_epoch().count(), std::memory_order_release);
    if (tt_dirty_ || (!personality_.is_neutral() && tt_color_ != root_color_)) {
        tt_->clear();
        clear_histories();
        tt_dirty_ = false;
    }
    tt_color_ = root_color_;
    for (int i = 0; i < MAX_PLY + 8; ++i) board_.makeNullMove();
    for (int i = 0; i < MAX_PLY + 8; ++i) board_.unmakeNullMove();
    (void)qsearch(-INF_SCORE, INF_SCORE, 0);
    return {pv_[0], pv_[0] + pv_len_[0]};
}

SearchResult Searcher::search(const Board& board, const SearchLimits& limits, const InfoCallback& on_info) {
    board_ = board;
    root_color_ = board.sideToMove();
    can_stop_ = false;
    nodes_ = 0;
    seldepth_ = 0;
    start_ticks_.store(std::chrono::steady_clock::now().time_since_epoch().count(), std::memory_order_release);
    pondering_.store(limits.ponder, std::memory_order_release);

    // Cached scores are invalid when the weights or (for asymmetric styles)
    // the engine's colour changed since they were stored.
    // Only the main searcher clears and ages the shared table; it does so before any helper starts.
    if (tt_dirty_ || (!personality_.is_neutral() && tt_color_ != root_color_)) {
        if (!helper_) tt_->clear();
        clear_histories();
        tt_dirty_ = false;
    }
    tt_color_ = root_color_;
    if (!helper_) tt_->new_search();
    for (auto& k : killers_) k[0] = k[1] = Move(Move::NO_MOVE);
    for (auto& side : history_)
        for (auto& row : side)
            for (auto& h : row) h = static_cast<std::int16_t>(h / 2);

    // Time management.
    soft_ms_ = hard_ms_ = 0;
    node_limit_ = limits.nodes;
    const bool white = root_color_ == Color::WHITE;
    // Clock values are capped at 2^40 ms (about 34 years): the budget arithmetic below and the stop test multiply
    // them by up to 160, and a `go wtime 4099276460824344804` overflowed (found by the nightly fuzzing run).
    constexpr std::int64_t MAX_CLOCK_MS = std::int64_t{1} << 40;
    const std::int64_t our_time = std::min(white ? limits.wtime : limits.btime, MAX_CLOCK_MS);
    const std::int64_t our_inc = std::min(white ? limits.winc : limits.binc, MAX_CLOCK_MS);
    const std::int64_t overhead = std::min(limits.move_overhead, MAX_CLOCK_MS);
    if (limits.movetime > 0) {
        // Fixed move time: iterate until the hard deadline (no early exit).
        hard_ms_ = std::max<std::int64_t>(1, std::min(limits.movetime, MAX_CLOCK_MS) - 5 - overhead);
    } else if (our_time >= 0 && !limits.infinite) {
        const int mtg = limits.movestogo > 0 ? limits.movestogo : 30;
        const std::int64_t reserve = std::min<std::int64_t>(50, our_time / 10);
        const std::int64_t usable = std::max<std::int64_t>(1, our_time - reserve - overhead);
        const std::int64_t base = usable / mtg + our_inc * 3 / 4;
        soft_ms_ = std::max<std::int64_t>(1, std::min(base, usable));
        hard_ms_ = std::max<std::int64_t>(1, std::min(usable / 3 + 1, base * 3));
        soft_ms_ = std::min(soft_ms_, hard_ms_);
    }

    // Grow the board's state history by MAX_PLY + margin entries up front (and
    // undo them): chess.hpp keeps it in a std::vector, so this guarantees that
    // makeMove/makeNullMove inside the search never reallocate.
    for (int i = 0; i < MAX_PLY + 8; ++i) board_.makeNullMove();
    for (int i = 0; i < MAX_PLY + 8; ++i) board_.unmakeNullMove();
    aspiration_researches_ = 0;

    // Root moves (restricted by searchmoves when given).
    Movelist legal;
    movegen::legalmoves(legal, board_);
    root_moves_.clear();
    for (const Move& m : legal) {
        if (limits.searchmoves.empty() ||
            std::find(limits.searchmoves.begin(), limits.searchmoves.end(), m) != limits.searchmoves.end())
            root_moves_.push_back(m);
    }

    SearchResult result;
    if (root_moves_.empty()) return result;

    // Tablebases (ARCHITECTURE.md §4): probe cardinality for this search, then the root ranking of `go`.
    tbhits_ = 0;
    root_tb_ranked_ = false;
    tb_cardinality_ = limits.tablebases ? std::min(tb_probe_limit_, tb::largest()) : 0;
    if (limits.tb_root) rank_root_by_tablebase();

    // Lazy SMP: helpers search the same root without limits of their own, sharing only the TT, until this
    // search ends (the guard stops and joins them on every exit path).
    struct HelperPool {
        std::vector<Searcher*> searchers;
        std::vector<std::thread> threads;
        ~HelperPool() {
            for (Searcher* h : searchers) h->request_stop();
            for (std::thread& t : threads) t.join();
        }
    } pool;
    const int helper_count = helper_ ? 0 : std::clamp(limits.threads, 1, MAX_THREADS) - 1;
    if (helper_count > 0) {
        ensure_helpers(helper_count);
        SearchLimits hl;
        hl.depth = limits.depth;
        hl.infinite = true;
        hl.multipv = 1;
        hl.searchmoves = limits.searchmoves;
        hl.tablebases = limits.tablebases;
        hl.tb_root = limits.tb_root;  // the same root moves as this search
        for (int i = 0; i < helper_count; ++i) {
            Searcher* h = helpers_[static_cast<std::size_t>(i)].get();
            h->reset_stop();
            pool.searchers.push_back(h);
            pool.threads.emplace_back([h, board, hl] { (void)h->search(board, hl); });
        }
    }

    // Initial ordering: MVV-LVA/SEE/TT heuristics.
    {
        TTEntry e;
        const Move tt_move = tt_->probe(board_.hash(), e) ? Move(e.move) : Move(Move::NO_MOVE);
        Movelist ordered;
        for (const Move& m : root_moves_) ordered.add(m);
        int scores[constants::MAX_MOVES];
        score_moves(ordered, scores, tt_move, 0);
        root_moves_.clear();
        for (int i = 0; i < static_cast<int>(ordered.size()); ++i) root_moves_.push_back(pick_next(ordered, scores, i));
    }
    root_scores_.assign(root_moves_.size(), -INF_SCORE);

    const int multipv = std::clamp(limits.multipv, 1, static_cast<int>(root_moves_.size()));
    const int max_depth = limits.depth > 0 ? std::min(limits.depth, MAX_DEPTH) : MAX_DEPTH;

    // Clock management state (ARCHITECTURE.md §4, Time): how many iterations in a row kept the best move,
    // and the previous iteration's score.
    Move prev_best(Move::NO_MOVE);
    int stability = 0;
    int prev_score = 0;

    // Line 1's search score of the last iteration: the displayed one may be a tablebase value.
    int last_score = 0;
    bool have_last = false;

    for (int depth = 1; depth <= max_depth; ++depth) {
        std::vector<RootLine> lines;
        std::vector<Move> excluded;
        bool aborted = false;
        seldepth_ = 0;
        for (int pvi = 0; pvi < multipv; ++pvi) {
            RootLine line;
            // Aspiration windows (ARCHITECTURE.md §4) on line 1 from depth 5,
            // unless the previous score is a mate score.
            int alpha = -INF_SCORE, beta = INF_SCORE, delta = ASPIRATION_DELTA, fails = 0;
            const bool aspirate = features_.aspiration && pvi == 0 && depth >= ASPIRATION_MIN_DEPTH && have_last &&
                                  !is_decisive(last_score);
            if (aspirate) {
                alpha = std::max(-INF_SCORE, last_score - delta);
                beta = std::min(INF_SCORE, last_score + delta);
            }
            while (true) {
                search_root(depth, alpha, beta, excluded, line);
                if (can_stop_ && stop_.load(std::memory_order_relaxed)) break;
                const bool fail_low = line.score <= alpha && alpha > -INF_SCORE;
                const bool fail_high = line.score >= beta && beta < INF_SCORE;
                if (!fail_low && !fail_high) break;
                ++aspiration_researches_;
                delta *= 2;
                if (++fails >= ASPIRATION_MAX_FAILS) {
                    alpha = -INF_SCORE;
                    beta = INF_SCORE;
                } else if (fail_low) {
                    alpha = std::max(-INF_SCORE, line.score - delta);
                } else {
                    beta = std::min(INF_SCORE, line.score + delta);
                }
            }
            if (can_stop_ && stop_.load(std::memory_order_relaxed)) {
                aborted = true;
                break;
            }
            line.depth = depth;
            line.seldepth = std::max(seldepth_, depth);
            excluded.push_back(line.move);
            lines.push_back(std::move(line));
        }
        if (aborted) break;

        std::stable_sort(lines.begin(), lines.end(),
                         [](const RootLine& a, const RootLine& b) { return a.score > b.score; });

        // Re-order root moves: PV moves first, then by last known score.
        std::vector<std::size_t> idx(root_moves_.size());
        std::iota(idx.begin(), idx.end(), 0);
        auto rank_of = [&](std::size_t i) -> long long {
            for (std::size_t k = 0; k < lines.size(); ++k)
                if (lines[k].move == root_moves_[i])
                    return static_cast<long long>(INF_SCORE) * 4 - static_cast<long long>(k);
            return root_scores_[i];
        };
        std::stable_sort(idx.begin(), idx.end(), [&](std::size_t a, std::size_t b) { return rank_of(a) > rank_of(b); });
        std::vector<Move> new_moves;
        std::vector<int> new_scores;
        for (std::size_t i : idx) {
            new_moves.push_back(root_moves_[i]);
            new_scores.push_back(root_scores_[i]);
        }
        root_moves_ = std::move(new_moves);
        root_scores_ = std::move(new_scores);

        last_score = lines.front().score;
        have_last = true;
        // Every kept root move has the same tablebase value; it replaces scores that are not mates.
        if (root_tb_ranked_)
            for (auto& l : lines)
                if (!is_mate_score(l.score)) l.score = root_tb_score_;
        result.lines = std::move(lines);
        result.depth = depth;
        result.seldepth = 0;
        for (const auto& l : result.lines) result.seldepth = std::max(result.seldepth, l.seldepth);
        result.nodes = nodes_;
        result.time_ms = elapsed_ms();
        result.hashfull = tt_->hashfull();
        result.tbhits = tbhits_;
        can_stop_ = true;

        if (on_info) on_info(result);

        if (limits.infinite || pondering_.load(std::memory_order_acquire)) continue;
        if (soft_ms_ > 0) {
            // A forced move needs no thought.
            if (root_moves_.size() == 1) break;
            const Move best_now = result.lines.front().move;
            const int score_now = last_score;
            stability = best_now == prev_best ? std::min(stability + 1, TM_MAX_STABILITY) : 0;
            // Scale (in percent): 150 for a new best move down to 85 after 5 stable iterations,
            // times 100 + drop·2/3 for a score that fell since the last iteration (clamped to [90, 160]).
            std::int64_t scale = 150 - 13 * stability;
            if (depth > 1 && !is_decisive(score_now) && !is_decisive(prev_score)) {
                const int drop = std::clamp(100 + (prev_score - score_now) * 2 / 3, 90, 160);
                scale = scale * drop / 100;
            }
            prev_best = best_now;
            prev_score = score_now;
            if (elapsed_ms() * 100 >= soft_ms_ * 6 / 10 * scale) break;
        }
        if (node_limit_ > 0 && nodes_ >= node_limit_) break;
        // A forced mate found with a full-width search cannot improve further.
        if (limits.depth == 0 && is_mate_score(result.lines.front().score) &&
            depth >= 2 * mate_in_moves(std::abs(result.lines.front().score)) + 2)
            break;
    }

    result.nodes = nodes_;
    result.time_ms = elapsed_ms();
    result.aspiration_researches = aspiration_researches_;
    result.tbhits = tbhits_;
    return result;
}

void Searcher::rank_root_by_tablebase() {
    if (tb_cardinality_ == 0 || !board_.castlingRights().isEmpty() || board_.occ().count() > tb_cardinality_) return;
    std::vector<tb::RootMove> ranked;
    bool used_dtz = false;
    if (!tb::rank_root(board_, board_.isRepetition(1), ranked, used_dtz)) return;
    tbhits_ += ranked.size();

    // Among the allowed root moves (searchmoves), keep those with the best rank.
    int best_rank = -INF_SCORE;
    tb::Wdl best_wdl = tb::Wdl::Draw;
    for (const auto& r : ranked) {
        if (std::find(root_moves_.begin(), root_moves_.end(), r.move) == root_moves_.end()) continue;
        if (r.rank > best_rank) {
            best_rank = r.rank;
            best_wdl = r.wdl;
        }
    }
    std::vector<Move> kept;
    for (const Move& m : root_moves_) {
        const auto it = std::find_if(ranked.begin(), ranked.end(), [&](const tb::RootMove& r) { return r.move == m; });
        if (it != ranked.end() && it->rank == best_rank) kept.push_back(m);
    }
    if (kept.empty()) return;
    root_moves_ = std::move(kept);
    root_tb_ranked_ = true;
    root_tb_wdl_ = best_wdl;
    root_tb_score_ = best_wdl == tb::Wdl::Win ? TB_WIN - 1 : best_wdl == tb::Wdl::Loss ? -TB_WIN + 1 : 0;
    // With DTZ every kept move keeps the result: the evaluation, not WDL scores, should lead the search to mate.
    if (used_dtz) tb_cardinality_ = 0;
}

}  // namespace regence
