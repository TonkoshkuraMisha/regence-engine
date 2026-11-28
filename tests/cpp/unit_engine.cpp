// Engine units: SEE, evaluation terms and symmetry, transposition table replacement, perft, the opening book and
// the coaching analyses (analysis.hpp).

#include <doctest.h>

#include <algorithm>
#include <cctype>
#include <numeric>
#include <string>

#include <chess.hpp>

#include "analysis.hpp"
#include "book.hpp"
#include "evaluator.hpp"
#include "search.hpp"
#include "tt.hpp"
#include "uci_ext.hpp"
#include "uci_parse.hpp"

using chess::Board;
using chess::Move;
using namespace regence;

namespace {

constexpr const char* KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";

// The colour-mirrored FEN: ranks reversed, piece colours swapped, side to move, castling and en passant flipped.
std::string mirror_fen(const std::string& fen) {
    const std::vector<std::string> f = split(fen);
    std::vector<std::string> ranks;
    std::string rank;
    for (const char c : f[0]) {
        if (c == '/') {
            ranks.push_back(rank);
            rank.clear();
        } else {
            rank += static_cast<char>(std::isupper(static_cast<unsigned char>(c)) ? std::tolower(c) : std::toupper(c));
        }
    }
    ranks.push_back(rank);
    std::reverse(ranks.begin(), ranks.end());
    std::string out;
    for (std::size_t i = 0; i < ranks.size(); ++i) out += (i ? "/" : "") + ranks[i];
    std::string castling = f[2];
    for (char& c : castling)
        if (c != '-')
            c = static_cast<char>(std::isupper(static_cast<unsigned char>(c)) ? std::tolower(c) : std::toupper(c));
    std::string ep = f[3];
    if (ep != "-") ep[1] = ep[1] == '3' ? '6' : '3';
    return out + (f[1] == "w" ? " b " : " w ") + castling + " " + ep + " " + f[4] + " " + f[5];
}

Move uci(const Board& b, const char* text) {
    const Move m = legal_uci_move(b, text);
    REQUIRE(m != Move::NO_MOVE);
    return m;
}

}  // namespace

TEST_CASE("SEE of simple exchanges") {
    Board b("1k1r4/1pp4p/p7/4p3/8/P5P1/1PP4P/2K1R3 w - - 0 1");
    CHECK(Searcher::see(b, uci(b, "e1e5")) == Evaluator::see_value(chess::PieceType::PAWN));  // undefended pawn
    b = Board("1k1r3q/1ppn3p/p4b2/4p3/8/P2N2P1/1PP1R1BP/2K1Q3 w - - 0 1");
    CHECK(Searcher::see(b, uci(b, "d3e5")) < 0);  // knight for pawn, recaptured
    b = Board(chess::constants::STARTPOS);
    CHECK(Searcher::see(b, uci(b, "e2e4")) == 0);  // quiet move
    b = Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    CHECK(Searcher::see(b, uci(b, "e1g1")) == 0);  // castling
}

TEST_CASE("evaluation decomposes exactly and is colour-symmetric") {
    const Evaluator ev;
    for (const char* fen :
         {chess::constants::STARTPOS, KIWIPETE, "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
          "r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8", "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1"}) {
        CAPTURE(fen);
        const EvalTrace t = ev.trace(Board(fen));
        CHECK(std::accumulate(t.cp.begin(), t.cp.end(), 0) == t.total);
        const EvalTrace m = ev.trace(Board(mirror_fen(fen)));
        CHECK(m.total == -t.total);
        CHECK(m.total_stm() == t.total_stm());
        CHECK(m.phase == t.phase);
        for (std::size_t term = 0; term < t.cp.size(); ++term) CHECK(m.cp[term] == -t.cp[term]);
        for (std::size_t f = 0; f < t.features.size(); ++f) {
            CHECK(m.features[f][0] == t.features[f][1]);
            CHECK(m.features[f][1] == t.features[f][0]);
        }
    }
}

TEST_CASE("material term counts the extra pawn") {
    const Evaluator ev;
    const EvalTrace up = ev.trace(Board("4k3/8/8/8/8/8/3P4/4K3 w - - 0 1"));
    const EvalTrace even = ev.trace(Board("4k3/8/8/8/8/8/8/4K3 w - - 0 1"));
    CHECK(even.cp[T_MATERIAL] == 0);
    CHECK(up.cp[T_MATERIAL] > 0);
    CHECK(up.total > even.total);
}

TEST_CASE("transposition table probe and replacement") {
    TranspositionTable tt(1);
    TTEntry e;
    const std::uint64_t k1 = 0x123456789ABCDEF0ULL;
    const std::uint64_t k2 = k1 + 1;  // same slot: the index uses the high bits of key * size
    CHECK_FALSE(tt.probe(k1, e));

    tt.store(k1, 8, 50, BOUND_LOWER, 77);
    REQUIRE(tt.probe(k1, e));
    CHECK(e.score == 50);
    CHECK(e.depth == 8);
    CHECK(e.move == 77);

    tt.store(k1, 3, 10, BOUND_UPPER, 0);  // same position, much shallower, not exact: kept
    REQUIRE(tt.probe(k1, e));
    CHECK(e.depth == 8);

    tt.store(k1, 8, 60, BOUND_EXACT, 0);  // exact replaces and keeps the old move when it has none
    REQUIRE(tt.probe(k1, e));
    CHECK(e.score == 60);
    CHECK(e.move == 77);

    tt.store(k2, 2, 5, BOUND_LOWER, 1);  // another position, shallow, same search: the deep entry stays
    CHECK(tt.probe(k1, e));
    CHECK_FALSE(tt.probe(k2, e));

    tt.new_search();  // an older search's entry gives way
    tt.store(k2, 2, 5, BOUND_LOWER, 1);
    CHECK(tt.probe(k2, e));
    CHECK_FALSE(tt.probe(k1, e));

    tt.clear();
    CHECK_FALSE(tt.probe(k2, e));
    CHECK(tt.hashfull() == 0);
}

TEST_CASE("perft of reference positions") {
    Board start(chess::constants::STARTPOS);
    CHECK(perft(start, 0) == 1);
    CHECK(perft(start, 3) == 8902);
    Board kiwipete(KIWIPETE);
    CHECK(perft(kiwipete, 2) == 2039);
    CHECK(kiwipete.getFen() == KIWIPETE);  // made and unmade
}

TEST_CASE("opening book lookup") {
    Book book;
    std::string err;
    CHECK_FALSE(book.parse("", err));
    CHECK_FALSE(err.empty());
    CHECK_FALSE(book.loaded());
    CHECK(book_code_uci(0xFFFF).empty());
    CHECK(book_code_uci(static_cast<std::uint16_t>(12 | (28 << 6))) == "e2e4");

    REQUIRE(book.load(std::string(REGENCE_SOURCE_DIR) + "/regence_sdk/books/human.rgbook", err));
    CHECK(book.loaded());
    CHECK(book.band_of(-1'000'000) == 0);
    const int band = book.band_of(1500);
    CHECK(book.bounds()[static_cast<std::size_t>(band)] <= 1500);
    const std::vector<BookMove> moves = book.moves(Board(chess::constants::STARTPOS), band);
    REQUIRE(moves.size() > 3);
    CHECK(chess::uci::moveToUci(moves.front().move) == "e2e4");
    CHECK(std::is_sorted(moves.begin(), moves.end(),
                         [](const BookMove& a, const BookMove& b) { return a.count > b.count; }));
    CHECK(book.moves(Board("8/8/8/8/8/8/k7/4K2R w K - 0 1"), band).empty());
}

TEST_CASE("normalized scores and the complexity formula") {
    CHECK(normalized_cp(35) == 35);
    CHECK(normalized_cp(5000) == 1900);
    CHECK(normalized_cp(-5000) == -1900);
    CHECK(complexity_score(0, 0, 0, false, 0, 0, 0, false) == 0.0);
    CHECK(complexity_score(40, 8, 0, true, 2, 30, 300, true) == doctest::Approx(1.0));
    CHECK(complexity_score(40, 8, 0, true, 2, 30, 300, false) == doctest::Approx(0.75));
    CHECK(complexity_score(20, 2, 2, false, 1, 15, 150, true) ==
          doctest::Approx(0.25 * 0.5 + 0.20 * 0.5 + 0.15 * 0.5 + 0.25 * 0.5 + 0.05 * 0.5));
}

TEST_CASE("analyze_move: delta_trace decomposes, the personality is restored") {
    Searcher s(1);
    Personality styled;
    styled.name = "styled";
    styled.weights[T_KING_SAFETY] = 200;
    s.set_personality(styled);
    const Board root(KIWIPETE);
    SearchLimits lim;
    lim.depth = 6;
    lim.multipv = 3;
    const auto a = analyze_move(s, root, uci(root, "e2a6"), lim);
    REQUIRE(a);
    CHECK(s.personality().name == "styled");
    CHECK(a->legal_moves == 48);
    CHECK(a->result.lines.size() == 3);
    CHECK(std::accumulate(a->delta_terms.begin(), a->delta_terms.end(), 0) == a->delta_total);
    CHECK(a->delta_cp == std::max(0, normalized_cp(a->best.score) - normalized_cp(a->played_line.score)));
    CHECK(a->is_best == (a->best.move == a->played));
    CHECK(a->complexity.legal_moves == 48);
    const std::string json = move_analysis_json(*a, s.evaluator(), false);
    CHECK(json.rfind(R"({"fen":")", 0) == 0);
    CHECK(json.find(R"("move":"e2a6")") != std::string::npos);
}

TEST_CASE("analyze_move with black to move: delta_trace is from black's point of view") {
    Searcher s(1);
    const Board root("4k3/8/8/8/3q4/8/3R4/4K3 b - - 0 1");  // the queen is attacked; Kf8 leaves it
    SearchLimits lim;
    lim.depth = 5;
    const auto a = analyze_move(s, root, uci(root, "e8f8"), lim);
    REQUIRE(a);
    CHECK_FALSE(a->is_best);
    CHECK(a->delta_cp > 500);
    CHECK(a->delta_total == -(a->played_trace.total - a->best_trace.total));
    CHECK(a->delta_total < 0);  // worse for black
    CHECK(std::accumulate(a->delta_terms.begin(), a->delta_terms.end(), 0) == a->delta_total);
    CHECK(a->delta_terms[T_MATERIAL] < 0);
}

TEST_CASE("analyze_move of the best move has a zero delta") {
    Searcher s(1);
    const Board root("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1");  // Rd8# is the only good move
    SearchLimits lim;
    lim.depth = 4;
    const auto a = analyze_move(s, root, uci(root, "d1d8"), lim);
    REQUIRE(a);
    CHECK(a->is_best);
    CHECK(a->delta_cp == 0);
    CHECK(a->delta_total == 0);
    CHECK(is_mate_score(a->best.score));
}

TEST_CASE("analyze_move: the threat is the opponent's best move after a pass, with its motifs") {
    Searcher s(1);
    const Board root("r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1");  // ...h6?? ignores Nc7+, the fork of king and rook
    SearchLimits lim;
    lim.depth = 6;
    const auto a = analyze_move(s, root, uci(root, "h7h6"), lim);
    REQUIRE(a);
    REQUIRE(a->has_threat);
    CHECK(a->threat_root.sideToMove() == chess::Color::WHITE);
    CHECK(chess::uci::moveToUci(a->threat.move) == "b5c7");
    CHECK(normalized_cp(a->best.score) + normalized_cp(a->threat.score) > 300);  // passing loses the rook
    REQUIRE_FALSE(a->threat_motifs.empty());
    CHECK(a->threat_motifs.front().kind == MotifKind::FORK);
    CHECK(a->threat_motifs.front().ply == 0);
    // The played move does not meet it: the played line goes on with the threat move.
    REQUIRE(a->played_line.pv.size() > 1);
    CHECK(a->played_line.pv[1] == a->threat.move);
}

TEST_CASE("Searcher histories: a saved state comes back exactly, a search trains it") {
    Searcher s(1);
    SearchLimits lim;
    lim.depth = 6;
    (void)s.search(Board(KIWIPETE), lim);
    const Searcher::Histories saved = s.histories();
    (void)s.search(Board("r3k3/7p/8/1N6/8/8/8/4K3 w - - 0 1"), lim);
    const Searcher::Histories trained = s.histories();
    CHECK((trained.quiet != saved.quiet || trained.cont != saved.cont || trained.corr != saved.corr));
    s.set_histories(saved);
    const Searcher::Histories back = s.histories();
    CHECK(back.quiet == saved.quiet);
    CHECK(back.cont == saved.cont);
    CHECK(back.capture == saved.capture);
    CHECK(back.corr == saved.corr);
    CHECK(back.counter == saved.counter);
}

TEST_CASE("search: absurd clock values neither overflow nor hang (nightly fuzzing input)") {
    Searcher s(1);
    SearchLimits lim;
    lim.wtime = 4099276460824344804;  // about 1.3e8 years
    lim.btime = 100;
    lim.winc = 4099276460824344804;
    lim.depth = 3;  // the time budget must not overflow before the depth limit ends the search
    const SearchResult r = s.search(Board(KIWIPETE), lim);
    REQUIRE_FALSE(r.lines.empty());
    CHECK(r.depth == 3);
    SearchLimits fixed;
    fixed.movetime = 9007199254740991;
    fixed.depth = 2;
    CHECK_FALSE(s.search(Board(KIWIPETE), fixed).lines.empty());
}

TEST_CASE("analyze_move: no threat when the mover is in check") {
    Searcher s(1);
    const Board root("4k3/8/8/8/8/8/4q3/4K3 w - - 0 1");  // the white king is in check from the queen
    SearchLimits lim;
    lim.depth = 4;
    const auto a = analyze_move(s, root, uci(root, "e1e2"), lim);
    REQUIRE(a);
    CHECK_FALSE(a->has_threat);
}
