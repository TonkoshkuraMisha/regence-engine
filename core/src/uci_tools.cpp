#include "uci_ext.hpp"

// Diagnostics and tuning commands (ARCHITECTURE.md §6, §10.2): `eval_json`, `see`, `eval_params`, `eval_coeffs`,
// `bench`, `perft` and `divide`.

#include <algorithm>
#include <array>
#include <chrono>

#include "evaluator.hpp"
#include "json_writer.hpp"
#include "uci_parse.hpp"

namespace regence {

using namespace chess;

std::uint64_t perft(Board& board, int depth) {
    Movelist moves;
    movegen::legalmoves(moves, board);
    if (depth <= 1) return depth == 1 ? moves.size() : 1;
    std::uint64_t n = 0;
    for (const Move& m : moves) {
        board.makeMove(m);
        n += perft(board, depth - 1);
        board.unmakeMove(m);
    }
    return n;
}

namespace {

std::uint64_t per_second(std::uint64_t nodes, long long ms) {
    return nodes * 1000 / static_cast<std::uint64_t>(std::max<long long>(1, ms));
}

long long elapsed_ms(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start).count();
}

std::string eval_params_json(const EvalParams& p) {
    JsonWriter w;
    w.begin_object().key("groups").begin_array();
    for (const ParamGroup& g : PARAM_GROUPS) {
        w.begin_object().field("name", g.name).field("offset", g.offset).field("size", g.size).end_object();
    }
    w.end_array().key("mg").begin_array();
    for (const auto& v : p.v) w.value(v.mg);
    w.end_array().key("eg").begin_array();
    for (const auto& v : p.v) w.value(v.eg);
    w.end_array().end_object();
    return "eval_params " + w.str();
}

}  // namespace

void UciEngine::cmd_eval_json(const std::vector<std::string>& t) {
    // eval_json            -> objective (neutral personality) breakdown
    // eval_json weighted   -> current personality, engine colour = side to move
    const std::string keyword = lower(t[0]) == "trace" ? "trace" : "eval_json";
    bool weighted = false;
    for (std::size_t i = 1; i < t.size(); ++i) {
        if (lower(t[i]) == "weighted") {
            weighted = true;
        } else {
            emit_error(keyword, "unknown argument '" + t[i] + "' (usage: eval_json [weighted])");
            return;
        }
    }
    EvalTrace tr;
    if (weighted)
        (void)searcher_.evaluator().evaluate(board_, personality_, board_.sideToMove(), &tr);
    else
        tr = searcher_.evaluator().trace(board_);
    emit(keyword + " " + tr.to_json(board_.getFen()));
}

void UciEngine::cmd_see(const std::vector<std::string>& t) {
    if (t.size() != 2) {
        emit_error("see", "usage: see <uci-move>");
        return;
    }
    const Move m = legal_uci_move(board_, t[1]);
    if (m == Move::NO_MOVE) {
        emit_error("see", "illegal move: " + t[1]);
        return;
    }
    JsonWriter w;
    w.begin_object().field("move", t[1]).field("value", Searcher::see(board_, m)).end_object();
    emit("see " + w.str());
}

void UciEngine::cmd_eval_params(const std::vector<std::string>& t) {
    // eval_params | eval_params set <index> <mg> <eg> | eval_params reset (ARCHITECTURE.md §10.2)
    static constexpr const char* usage = "usage: eval_params [set <index> <mg> <eg> | reset]";
    if (t.size() == 1) {
        emit(eval_params_json(searcher_.evaluator().params()));
        return;
    }
    const std::string sub = lower(t[1]);
    EvalParams next = searcher_.evaluator().params();
    if (sub == "reset" && t.size() == 2) {
        next = Evaluator::default_params();
    } else if (sub == "set" && t.size() == 5) {
        long long index = 0, mg = 0, eg = 0;
        if (!parse_int(t[2], index) || !parse_int(t[3], mg) || !parse_int(t[4], eg)) {
            emit_error("eval_params", usage);
            return;
        }
        if (index < 0 || index >= P_COUNT) {
            emit_error("eval_params", "index out of range 0.." + std::to_string(P_COUNT - 1) + ": " + t[2]);
            return;
        }
        if (mg < -PARAM_LIMIT || mg > PARAM_LIMIT || eg < -PARAM_LIMIT || eg > PARAM_LIMIT) {
            emit_error("eval_params", "values must be within +-" + std::to_string(PARAM_LIMIT));
            return;
        }
        next.v[static_cast<std::size_t>(index)] = {static_cast<int>(mg), static_cast<int>(eg)};
    } else {
        emit_error("eval_params", usage);
        return;
    }
    searcher_.set_eval_params(next);  // no cached score of the old parameters may survive
    emit(eval_params_json(searcher_.evaluator().params()));
}

void UciEngine::cmd_eval_coeffs() {
    EvalCoeffs co;
    const int total = searcher_.evaluator().coefficients(board_, co);
    JsonWriter w;
    w.begin_object()
        .field("phase", Evaluator::phase(board_))
        .field("total", total)
        .key("fixed")
        .begin_object()
        .field("mg", co.fixed.mg)
        .field("eg", co.fixed.eg)
        .end_object()
        .key("coeffs")
        .begin_array();
    for (std::size_t i = 0; i < co.count.size(); ++i) {
        if (co.count[i] == 0) continue;
        w.begin_array().value(i).value(co.count[i]).end_array();
    }
    w.end_array().end_object();
    emit("eval_coeffs " + w.str());
}

void UciEngine::cmd_bench(const std::vector<std::string>& t) {
    // bench [depth N]: fixed positions, neutral personality, fresh hash per position.
    int depth = BENCH_DEFAULT_DEPTH;
    for (std::size_t i = 1; i < t.size(); i += 2) {
        if (lower(t[i]) != "depth") {
            emit_error("bench", "unknown parameter '" + t[i] + "' (usage: bench [depth 1..20])");
            return;
        }
        long long v = 0;
        if (i + 1 >= t.size() || !parse_int(t[i + 1], v) || v < 1 || v > BENCH_MAX_DEPTH) {
            emit_error("bench", "usage: bench [depth 1..20]");
            return;
        }
        depth = static_cast<int>(v);
    }
    static const std::array<const char*, 8> positions = {
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
        "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
        "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
        "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
        "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
        "r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8",
        "8/5pk1/6p1/8/3R4/6P1/5PK1/3r4 w - - 0 1",
    };
    launch([this, depth]() {
        const Personality saved = searcher_.personality();
        searcher_.set_personality(Personality{});
        // The signature must not depend on the user's Hash setting: bench always uses the default size.
        if (hash_mb_ != DEFAULT_HASH_MB) searcher_.set_hash(DEFAULT_HASH_MB);
        // The signature never depends on SearchFeatures: every technique is on during bench.
        const SearchFeatures saved_features = searcher_.features();
        searcher_.set_features(SearchFeatures{});
        SearchLimits lim;
        lim.depth = depth;
        lim.tablebases = false;  // the signature must not depend on SyzygyPath
        std::uint64_t total = 0;
        std::vector<std::uint64_t> per;
        const auto start = std::chrono::steady_clock::now();
        for (const char* fen : positions) {
            if (stop_requested_.load()) break;
            searcher_.clear();
            const SearchResult r = searcher_.search(Board(fen), lim);
            total += r.nodes;
            per.push_back(r.nodes);
        }
        const long long ms = elapsed_ms(start);
        if (hash_mb_ != DEFAULT_HASH_MB) searcher_.set_hash(hash_mb_);
        searcher_.clear();
        searcher_.set_personality(saved);
        searcher_.set_features(saved_features);
        // A stopped search returns early: its node counts are not the signature, so never report them as one.
        if (stop_requested_.load()) {
            emit_error("bench", "interrupted by stop/quit before completion; no signature reported");
            return;
        }
        JsonWriter w;
        w.begin_object()
            .field("depth", depth)
            .field("positions", positions.size())
            .field("nodes", total)
            .field("time_ms", ms)
            .field("nps", per_second(total, ms))
            .key("per_position")
            .begin_array();
        for (const std::uint64_t n : per) w.value(n);
        w.end_array().end_object();
        emit("bench " + w.str());
    });
}

void UciEngine::cmd_perft(const std::vector<std::string>& t, bool divide) {
    long long depth = 0;
    if (t.size() < 2 || !parse_int(t[1], depth) || depth < 0 || depth > 12) {
        emit_error(divide ? "divide" : "perft", "usage: perft <depth 0..12>");
        return;
    }
    const auto start = std::chrono::steady_clock::now();
    Board b = board_;
    std::uint64_t total = 0;
    std::vector<std::pair<std::string, std::uint64_t>> per_move;
    if (divide && depth >= 1) {
        Movelist moves;
        movegen::legalmoves(moves, b);
        for (const Move& m : moves) {
            b.makeMove(m);
            const std::uint64_t n = perft(b, static_cast<int>(depth) - 1);
            b.unmakeMove(m);
            total += n;
            per_move.emplace_back(move_str(m), n);
        }
    } else {
        total = perft(b, static_cast<int>(depth));
    }
    const long long ms = elapsed_ms(start);
    JsonWriter w;
    w.begin_object()
        .field("depth", depth)
        .field("nodes", total)
        .field("time_ms", ms)
        .field("nps", per_second(total, ms));
    if (divide) {
        w.key("moves").begin_object();
        for (const auto& [move, n] : per_move) w.field(move, n);
        w.end_object();
    }
    w.end_object();
    emit(std::string(divide ? "divide " : "perft ") + w.str());
}

}  // namespace regence
