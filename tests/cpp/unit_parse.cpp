// Protocol input parsing (uci_parse.hpp): integers, moves in UCI and SAN, FEN checks, SearchFeatures, limits;
// and the set_personality document (personality_json.hpp).

#include <doctest.h>

#include <string>

#include <chess.hpp>

#include "json.hpp"
#include "personality_json.hpp"
#include "uci_parse.hpp"

using chess::Board;
using chess::Move;
using namespace regence;

namespace {

bool board_from(const std::string& fen, Board& b, bool chess960 = false) {
    b.set960(chess960);
    return fen_placement_well_formed(fen) && castling_field_charset(fen) && b.setFen(fen);
}

}  // namespace

TEST_CASE("split and lower") {
    CHECK(split("  go  depth\t5 ") == std::vector<std::string>{"go", "depth", "5"});
    CHECK(split("").empty());
    CHECK(lower("SetOption NAME") == "setoption name");
}

TEST_CASE("parse_int accepts whole base-10 integers only") {
    long long v = 0;
    CHECK(parse_int("42", v));
    CHECK(v == 42);
    CHECK(parse_int("+7", v));
    CHECK(v == 7);
    CHECK(parse_int("-0", v));
    CHECK(v == 0);
    CHECK(parse_int("-9223372036854775808", v));
    CHECK_FALSE(parse_int("9223372036854775808", v));  // overflow
    for (const char* bad : {"", "+", "++5", "+-5", "12a", " 1", "1 ", "0x10", "1e3"}) CHECK_FALSE(parse_int(bad, v));
}

TEST_CASE("parse_number for unsigned and floating types") {
    std::uint64_t u = 0;
    CHECK(parse_number(std::string("18446744073709551615"), u));
    CHECK(u == 18446744073709551615ULL);
    CHECK_FALSE(parse_number(std::string("-1"), u));
    double d = 0.0;
    CHECK(parse_number(std::string("0.25"), d));
    CHECK(d == 0.25);
    CHECK_FALSE(parse_number(std::string("0.25x"), d));
}

TEST_CASE("UCI moves: shape first, then legality") {
    const Board b(chess::constants::STARTPOS);
    CHECK(parse_uci_move(b, "weighted") == Move::NO_MOVE);  // was an out-of-range square before the shape check
    CHECK(parse_uci_move(b, "e2e4") != Move::NO_MOVE);
    CHECK(parse_uci_move(b, "e7e8x") == Move::NO_MOVE);
    CHECK(parse_uci_move(b, "i2i4") == Move::NO_MOVE);
    CHECK(legal_uci_move(b, "e2e4") != Move::NO_MOVE);
    CHECK(legal_uci_move(b, "e2e5") == Move::NO_MOVE);
    CHECK(legal_uci_move(b, "e7e5") == Move::NO_MOVE);  // not the side to move
}

TEST_CASE("san_key drops what does not identify a move") {
    CHECK(san_key("Qxf7#") == "Qxf7");
    CHECK(san_key("e8=Q+") == "e8Q");
    CHECK(san_key("exd6e.p.") == "exd6");
    CHECK(san_key("0-0") == "O-O");
    CHECK(san_key("0-0-0") == "O-O-O");
    CHECK(san_key("Nf3!?") == "Nf3");
}

TEST_CASE("SAN moves are matched against the legal moves") {
    Board b(chess::constants::STARTPOS);
    CHECK(chess::uci::moveToUci(legal_san_move(b, "Nf3")) == "g1f3");
    CHECK(legal_san_move(b, "Nf4") == Move::NO_MOVE);
    CHECK(legal_san_move(b, "") == Move::NO_MOVE);

    Board castle;
    REQUIRE(board_from("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", castle));
    CHECK(chess::uci::moveToUci(legal_san_move(castle, "0-0")) == "e1g1");
    CHECK(chess::uci::moveToUci(legal_san_move(castle, "O-O-O")) == "e1c1");

    Board knights;  // knights on b1 and f1 both reach d2
    REQUIRE(board_from("4k3/8/8/8/8/8/8/1N2KN2 w - - 0 1", knights));
    CHECK(legal_san_move(knights, "Nd2") == Move::NO_MOVE);  // ambiguous, so no match
    CHECK(chess::uci::moveToUci(legal_san_move(knights, "Nbd2")) == "b1d2");

    Board promo;
    REQUIRE(board_from("8/4P3/8/8/8/8/k7/4K3 w - - 0 1", promo));
    CHECK(chess::uci::moveToUci(legal_san_move(promo, "e8=Q+")) == "e7e8q");
    CHECK(chess::uci::moveToUci(legal_san_move(promo, "e8N")) == "e7e8n");
}

TEST_CASE("FEN placement must be 8 ranks of 8 squares with one king each") {
    CHECK(fen_placement_well_formed("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"));
    CHECK_FALSE(fen_placement_well_formed("Pp7/8/8/8/8/8/8/k6K w - - 0 1"));  // 9 squares
    CHECK_FALSE(fen_placement_well_formed("8/8/8/8/8/8/8/8/k6K w - - 0 1"));  // 9 ranks
    CHECK_FALSE(fen_placement_well_formed("8/8/8/8/8/8/8/7K w - - 0 1"));     // no black king
    CHECK_FALSE(fen_placement_well_formed("8/8/8/8/8/8/8/kk5K w - - 0 1"));   // two black kings
    CHECK_FALSE(fen_placement_well_formed("8/8/8/8/8/8/8/k6X w - - 0 1"));    // not a piece letter
    CHECK_FALSE(fen_placement_well_formed(""));
}

TEST_CASE("castling field spellings") {
    CHECK(standard_castling_field("8/8/8/8/8/8/8/8 w KQkq - 0 1"));
    CHECK_FALSE(standard_castling_field("8/8/8/8/8/8/8/8 w HAha - 0 1"));
    CHECK(castling_field_charset("8/8/8/8/8/8/8/8 w HAha - 0 1"));
    CHECK_FALSE(castling_field_charset("8/8/8/8/8/8/8/8 w KQxq - 0 1"));
}

TEST_CASE("positions search can rely on") {
    Board b;
    REQUIRE(board_from("4k3/8/8/8/8/8/8/4K3 w - - 0 1", b));
    CHECK(position_legal(b));
    REQUIRE(board_from("4k3/4Q3/8/8/8/8/8/4K3 w - - 0 1", b));  // black in check with white to move
    CHECK_FALSE(position_legal(b));
    REQUIRE(board_from("4k2P/8/8/8/8/8/8/4K3 w - - 0 1", b));  // pawn on the last rank
    CHECK_FALSE(position_legal(b));
}

TEST_CASE("en passant square must follow a double push") {
    Board b;
    REQUIRE(board_from("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", b));
    CHECK(en_passant_consistent(b));
    REQUIRE(board_from("4k3/8/8/4P3/8/8/8/4K3 w - d6 0 1", b));  // no pawn on d5
    CHECK_FALSE(en_passant_consistent(b));
    // The pawn cannot have come from d7 (a knight stands there) or passed over d6 (a knight stands there).
    // A square on the wrong rank never reaches this check: chess-library already drops it in setFen.
    REQUIRE(board_from("4k3/3n4/8/3pP3/8/8/8/4K3 w - d6 0 1", b));
    CHECK_FALSE(en_passant_consistent(b));
    REQUIRE(board_from("4k3/8/3n4/3pP3/8/8/8/4K3 w - d6 0 1", b));
    CHECK_FALSE(en_passant_consistent(b));
}

TEST_CASE("castling rights need their king and rook") {
    Board b;
    REQUIRE(board_from("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", b));
    CHECK(castling_rights_consistent(b, false));
    REQUIRE(board_from("r3k2r/8/8/8/8/8/8/R4K1R w KQkq - 0 1", b));  // white king on f1
    CHECK_FALSE(castling_rights_consistent(b, false));
}

TEST_CASE("SearchFeatures values") {
    SearchFeatures f;
    std::string err;
    CHECK(parse_search_features("all,-nmp", f, err));
    CHECK_FALSE(f.nmp);
    CHECK(f.se);
    CHECK(search_features_text(f) == "rfp iir se lmp futility see_pruning lmr correction aspiration");
    CHECK(parse_search_features("none,+se", f, err));
    CHECK(search_features_text(f) == "se");
    CHECK(parse_search_features("none", f, err));
    CHECK(search_features_text(f) == "none");

    SearchFeatures g;
    CHECK_FALSE(parse_search_features("-nmp,bogus", g, err));
    CHECK(err.find("unknown switch 'bogus'") == 0);
    CHECK(g.nmp);  // unchanged on error
    CHECK_FALSE(parse_search_features("", g, err));
}

TEST_CASE("numeric go keywords") {
    for (const char* k :
         {"depth", "movetime", "nodes", "wtime", "btime", "winc", "binc", "movestogo", "multipv", "mate"})
        CHECK(is_numeric_go_key(k));
    CHECK_FALSE(is_numeric_go_key("infinite"));
    CHECK_FALSE(is_numeric_go_key("ponder"));
}

TEST_CASE("search limits of analyse and explain") {
    SearchLimits lim;
    bool traces = false;
    std::string err;
    CHECK(parse_limits(split("analyse depth 500 nodes 10 multipv 0 traces"), 1, lim, traces, err));
    CHECK(lim.depth == Searcher::MAX_DEPTH);
    CHECK(lim.nodes == 10);
    CHECK(lim.multipv == 1);
    CHECK(traces);
    CHECK(parse_limits(split("x multipv 100 movetime 5"), 1, lim, traces, err));
    CHECK(lim.multipv == 64);
    CHECK(lim.movetime == 5);
    CHECK_FALSE(parse_limits(split("x depth"), 1, lim, traces, err));
    CHECK(err == "missing value for 'depth'");
    CHECK_FALSE(parse_limits(split("x depth -1"), 1, lim, traces, err));
    CHECK(err == "invalid value for 'depth': -1");
    CHECK_FALSE(parse_limits(split("x foo 3"), 1, lim, traces, err));
    CHECK(err == "unknown parameter 'foo'");
}

TEST_CASE("set_personality documents") {
    json::ParseError perr;
    const auto doc =
        json::parse(R"({"name":"tal","weights":{"king_safety":150},"bot":{"enabled":true,"seed":7}})", perr);
    REQUIRE(doc);
    Personality p;
    std::string err;
    REQUIRE(apply_personality(*doc, p, err));
    CHECK(p.name == "tal");
    CHECK(p.bot_mode);
    CHECK(p.seed == 7U);
    const std::string reply = personality_json(p);
    CHECK(reply.find(R"("name":"tal")") != std::string::npos);
    CHECK(reply.find(R"("king_safety":150)") != std::string::npos);
    CHECK(reply.find(R"("bot":{"enabled":true,"target_elo":3200,"temperature":10,"multipv":6,"seed":7})") !=
          std::string::npos);

    const auto check_error = [](const char* text, const char* expected) {
        json::ParseError e;
        const auto d = json::parse(text, e);
        REQUIRE(d);
        Personality q;
        std::string message;
        CHECK_FALSE(apply_personality(*d, q, message));
        CHECK(message == expected);
    };
    check_error(R"({"bogus":1})", "unknown key 'bogus'");
    check_error(R"({"weights":{"material":401}})", "'weights.material' must be an integer in [0, 400]");
    check_error(R"({"weights":{"x":1}})", "unknown key 'weights.x'");
    check_error(R"({"name":"a b"})", "'name' must be 1-64 printable ASCII characters without spaces");
    check_error(R"({"bot":{"enabled":1}})", "'bot.enabled' must be a boolean, got a number");
    check_error(R"({"contempt":1.5})", "'contempt' must be an integer in [-500, 500], got a non-integer number");
    check_error(R"([1])", "expected a JSON object, got a array");
}
