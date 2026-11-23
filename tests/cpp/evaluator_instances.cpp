// Self-test: evaluation parameters belong to an Evaluator instance, not to the process (TODO technical debt,
// ARCHITECTURE §10.2). Two evaluators and two searchers with different parameters live side by side, also searching
// concurrently, without affecting each other. Run by tests/test_cpp_selftest.py; prints "selftest ok <n> checks".

#include <chess.hpp>

#include <cstdio>
#include <cstdlib>
#include <thread>

#include "evaluator.hpp"
#include "search.hpp"

namespace {

int g_checks = 0;

void check(bool ok, const char* what) {
    ++g_checks;
    if (!ok) {
        std::printf("selftest FAILED: %s\n", what);
        std::exit(1);
    }
}

constexpr const char* WHITE_UP_A_PAWN = "4k3/8/8/8/8/8/3P4/4K3 w - - 0 1";
constexpr const char* KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";

regence::EvalParams heavier_pawn() {
    regence::EvalParams p = regence::Evaluator::default_params();
    p.v[regence::P_MATERIAL].mg += 100;
    p.v[regence::P_MATERIAL].eg += 100;
    return p;
}

std::uint64_t search_nodes(regence::Searcher& s, const char* fen) {
    regence::SearchLimits lim;
    lim.depth = 8;
    return s.search(chess::Board(fen), lim).nodes;
}

}  // namespace

int main() {
    using regence::Evaluator;
    const chess::Board board(WHITE_UP_A_PAWN);

    // Two evaluators, two parameter sets.
    const Evaluator plain;
    Evaluator heavy(heavier_pawn());
    const int base = plain.trace(board).total;
    check(heavy.trace(board).total == base + 100, "the heavier pawn adds exactly 100 cp to a one-pawn position");
    check(plain.trace(board).total == base, "changing one evaluator leaves the other unchanged");
    check(plain.params().v == Evaluator::default_params().v, "a default evaluator holds the default parameters");
    heavy.set_params(Evaluator::default_params());
    check(heavy.trace(board).total == base, "set_params replaces an instance's parameters");

    // Two searchers: different parameters give different trees, and each is independent of the other.
    regence::Searcher a(1);
    regence::Searcher b(1);
    b.set_eval_params(heavier_pawn());
    check(b.evaluator().params().v[regence::P_MATERIAL].mg == heavier_pawn().v[regence::P_MATERIAL].mg,
          "a searcher reports its own parameters");
    check(a.evaluator().params().v == Evaluator::default_params().v, "the other searcher keeps the defaults");
    const std::uint64_t alone_a = search_nodes(a, KIWIPETE);
    const std::uint64_t alone_b = search_nodes(b, KIWIPETE);
    check(alone_a != alone_b, "different parameters search different trees");

    // The same searches concurrently, from cleared tables: identical node counts.
    a.clear();
    b.clear();
    std::uint64_t par_a = 0;
    std::uint64_t par_b = 0;
    std::thread ta([&] { par_a = search_nodes(a, KIWIPETE); });
    std::thread tb([&] { par_b = search_nodes(b, KIWIPETE); });
    ta.join();
    tb.join();
    check(par_a == alone_a && par_b == alone_b, "concurrent searchers with different parameters do not interfere");

    std::printf("selftest ok %d checks\n", g_checks);
    return 0;
}
