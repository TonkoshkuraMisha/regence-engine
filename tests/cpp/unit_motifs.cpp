// Tactical motifs (ARCHITECTURE.md §6.7, M16): one hand-built position per rule, the confirmation thresholds, the
// cases each rule must not fire on, and colour symmetry.

#include <doctest.h>

#include <algorithm>
#include <cctype>
#include <string>
#include <vector>

#include <chess.hpp>

#include "motifs.hpp"
#include "uci_parse.hpp"

using chess::Board;
using chess::Move;
using namespace regence;

namespace {

// The moves of `line` (UCI, separated by blanks) from `fen`; every one must be legal.
std::vector<Move> moves_of(const std::string& fen, const std::string& line) {
    Board b(fen);
    std::vector<Move> moves;
    for (const std::string& text : split(line)) {
        const Move m = legal_uci_move(b, text);
        REQUIRE_MESSAGE(m != Move::NO_MOVE, "illegal move " << text << " in " << b.getFen());
        moves.push_back(m);
        b.makeMove(m);
    }
    return moves;
}

std::string describe(const Motif& m) {
    std::string s = std::string(MOTIF_NAMES[static_cast<std::size_t>(m.kind)]) + "@" + std::to_string(m.ply) + ":";
    for (std::size_t i = 0; i < m.squares.size(); ++i) {
        if (i > 0) s += ',';
        s += static_cast<std::string>(m.squares[i]);
    }
    return s;
}

// Every motif of the line as "name@ply:sq,sq,...".
std::vector<std::string> motifs_of(const std::string& fen, const std::string& line) {
    std::vector<std::string> out;
    for (const Motif& m : detect_motifs(Board(fen), moves_of(fen, line))) out.push_back(describe(m));
    return out;
}

bool has(const std::vector<std::string>& motifs, const std::string& prefix) {
    return std::any_of(motifs.begin(), motifs.end(), [&](const std::string& m) { return m.rfind(prefix, 0) == 0; });
}

// Colour mirror of a FEN and of a UCI move (ranks flipped, colours swapped).
std::string mirror_fen(const std::string& fen) {
    const std::vector<std::string> f = split(fen);
    std::vector<std::string> ranks{""};
    for (const char c : f[0]) {
        if (c == '/')
            ranks.emplace_back();
        else
            ranks.back() +=
                static_cast<char>(std::isupper(static_cast<unsigned char>(c)) ? std::tolower(c) : std::toupper(c));
    }
    std::string board;
    for (auto it = ranks.rbegin(); it != ranks.rend(); ++it) board += (board.empty() ? "" : "/") + *it;
    return board + (f[1] == "w" ? " b " : " w ") + "- - 0 1";
}

// Ranks of the squares in `text` flipped; in a described motif only after its ':' (the ply stays).
std::string mirror_squares(std::string text) {
    const std::size_t colon = text.find(':');
    for (std::size_t i = colon == std::string::npos ? 0 : colon; i < text.size(); ++i)
        if (text[i] >= '1' && text[i] <= '8') text[i] = static_cast<char>('9' - (text[i] - '0'));
    return text;
}

}  // namespace

TEST_CASE("hanging piece: an undefended piece is taken, an exchange or a defended piece is not") {
    CHECK(motifs_of("4k3/8/8/3n4/8/8/8/3RK3 w - - 0 1", "d1d5") == std::vector<std::string>{"hanging_piece@0:d5"});
    // Defended by the e6 pawn: the rook is lost for the knight.
    CHECK(motifs_of("4k3/8/4p3/3n4/8/8/8/3RK3 w - - 0 1", "d1d5 e6d5").empty());
    // A recapture: black takes the defended bishop, white takes back the undefended knight.
    CHECK_FALSE(has(motifs_of("4k3/8/8/3B4/8/2n5/8/3RK3 b - - 0 1", "c3d5 d1d5"), "hanging_piece"));
}

TEST_CASE("fork: two targets and the line wins material") {
    const std::string fen = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1";
    CHECK(motifs_of(fen, "b5c7 e8e7 c7a8") == std::vector<std::string>{"fork@0:c7,a8,e8"});
    // The same move without the win of the rook in the line is not confirmed.
    CHECK(motifs_of(fen, "b5c7").empty());
    // One attacked piece that is then won is not a fork.
    CHECK(motifs_of("4k3/8/8/3n4/8/8/8/R3K3 w - - 0 1", "a1a5 e8e7 a5d5").empty());
    // The queen takes the forking knight and is taken back on f7: the fork won the queen. The rook took back
    // through the square the queen left, so it is also an x-ray (listed after the fork, which the coach names).
    CHECK(motifs_of("3r3k/6pp/8/4N3/5q2/8/8/5RK1 w - - 0 1", "e5f7 f4f7 f1f7") ==
          std::vector<std::string>{"fork@0:f7,d8,h8", "x_ray@0:f1,f7,f4"});
    // The queen is taken by a rook and taken back with mate: a sacrifice for the back rank, not a fork.
    CHECK_FALSE(has(motifs_of("3r2k1/5ppp/8/8/8/8/4QPPP/4R1K1 w - - 0 1", "e2e8 d8e8 e1e8"), "fork"));
    // The knight is taken at once and the queen falls to the rook it uncovered: a discovered attack, not a fork.
    const std::vector<std::string> uncovered = motifs_of("6k1/3q1ppp/8/3N4/8/8/8/3R2K1 w - - 0 1", "d5f6 g7f6 d1d7");
    CHECK_FALSE(has(uncovered, "fork"));
    CHECK(has(uncovered, "discovered_attack@0:d1,d7,d5"));
}

TEST_CASE("pin: a new pin, or an attack on a pinned piece, that wins material") {
    CHECK(has(motifs_of("4k3/3q3p/8/8/P7/8/8/4KB2 w - - 0 1", "f1b5 h7h6 b5d7 e8d7"), "pin@0:b5,d7,e8"));
    // The pin existed before the first move: no pin at ply 0.
    CHECK_FALSE(has(motifs_of("4k3/3q3p/8/1B6/P7/8/8/4K3 w - - 0 1", "e1e2 h7h6 b5d7 e8d7"), "pin@0"));
    // The pawn attacks the pinned knight.
    CHECK(has(motifs_of("4k3/3n4/8/1B2P3/8/8/8/4K3 w - - 0 1", "e5e6 e8e7 e6d7"), "pin@0:b5,d7,e8"));
    // The bishop's only defender is the pinned knight, so Rxe5+ cannot be answered by Nxe5.
    CHECK(motifs_of("4k3/3n4/8/1B2b3/8/8/8/4R1K1 w - - 0 1", "e1e5") == std::vector<std::string>{"pin@0:b5,d7,e8"});
    // The f7 pawn is pinned, so it cannot take the queen on e6 (Qe6+ Kd8 Qxh3).
    CHECK(has(motifs_of("4k3/5p2/8/7B/2Q5/7r/8/4K3 w - - 0 1", "c4e6 e8d8 e6h3"), "pin@0:h5,f7,e8"));
    // The new pin stands but the line wins the a7 rook instead: the pin is beside the point.
    CHECK(motifs_of("4k3/r2n3p/8/8/8/8/8/R3KB2 w - - 0 1", "f1b5 h7h6 a1a7").empty());
    // A newly pinned pawn is not reported.
    CHECK_FALSE(has(motifs_of("4k3/3p4/8/8/8/8/8/4KB2 w - - 0 1", "f1b5 e8f8 b5d7"), "pin"));
}

TEST_CASE("skewer: the front piece moves and the one behind it is taken") {
    const std::vector<std::string> m = motifs_of("8/8/8/8/4k1q1/8/8/R3K3 w - - 0 1", "a1a4 e4e5 a4g4");
    CHECK(has(m, "skewer@0:a4,e4,g4"));
    // The queen is undefended when it is taken, but the skewer won it: only a first move takes a hanging piece.
    CHECK_FALSE(has(m, "hanging_piece"));
    // Without the capture behind the king there is no skewer.
    CHECK_FALSE(has(motifs_of("8/8/8/8/4k1q1/8/8/R3K3 w - - 0 1", "a1a4 e4e5 a4a5"), "skewer"));
}

TEST_CASE("discovered attack and discovered check") {
    CHECK(has(motifs_of("3q3k/8/8/8/3N4/8/8/2KR4 w - - 0 1", "d4f5 h8g8 d1d8"), "discovered_attack@0:d1,d8,d4"));
    // The queen escapes and the knight takes the rook instead: the uncovered attack was not what won (Lichess tags
    // such lines differently, §11.4).
    CHECK(motifs_of("3q3k/4r3/8/8/3N4/8/8/2KR4 w - - 0 1", "d4f5 d8a5 f5e7").empty());
    const std::vector<std::string> check = motifs_of("4k3/3q4/8/8/4N3/8/8/K3R3 w - - 0 1", "e4c5 e8d8 c5d7 d8d7");
    CHECK(has(check, "discovered_attack@0:e1,e8,e4"));
    CHECK(has(check, "discovered_check@0:e1,e8,e4"));
    CHECK_FALSE(has(check, "double_check"));
    // A discovered check that only drives the king, the queen won two moves later: a discovered check only.
    const std::vector<std::string> later = motifs_of("4k3/3q4/8/8/4N3/8/8/K3R3 w - - 0 1", "e4c5 e8d8 a1b1 d8c8 c5d7");
    CHECK(has(later, "discovered_check@0:e1,e8,e4"));
    CHECK_FALSE(has(later, "discovered_attack"));
}

TEST_CASE("double check needs no confirmation; the discovered check of the same move does") {
    const std::vector<std::string> m = motifs_of("4k3/8/8/8/4N3/8/8/K3R3 w - - 0 1", "e4f6");
    CHECK(has(m, "double_check@0:e1,f6,e8"));
    CHECK_FALSE(has(m, "discovered_check"));
}

TEST_CASE("removal of the defender") {
    const std::vector<std::string> m = motifs_of("4k3/2n5/8/B2r4/8/8/8/3RK3 w - - 0 1", "a5c7 e8e7 d1d5");
    CHECK(has(m, "removal_of_defender@0:c7,d5"));
    CHECK(has(m, "hanging_piece@0:c7"));
    // Not with check: the tempo of the check wins the piece (Lichess 002VP: ...Bd5 Bxf6+ Kf5 Bxd5).
    CHECK_FALSE(
        has(motifs_of("8/6p1/2B1bn2/6k1/3B4/6K1/4P3/8 b - - 4 44", "e6d5 d4f6 g5f5 c6d5"), "removal_of_defender"));
    // Not by the king (Lichess 00Wyh: Rd2+ Kxe4 is the king collecting a knight, then Nd6).
    CHECK_FALSE(has(motifs_of("2r5/8/8/pNp1r2p/3kNppP/1P1P4/2R2K2/8 b - - 2 42", "d4d3 c2d2 d3e4 b5d6"),
                    "removal_of_defender"));
    // Not a pawn as the defender (Lichess 0128O: Rxd7 Qxd7 Be6+ takes the pawn that guarded e6).
    CHECK_FALSE(
        has(motifs_of("r4rk1/1q1p2pp/p1b1p3/2p1Q3/8/1B6/PPP2PPP/3RR1K1 b - - 0 21", "c6g2 d1d7 b7d7 b3e6 g8h8 e6d7"),
            "removal_of_defender"));
}

TEST_CASE("deflection: the defender takes the sacrifice and leaves the square it guarded") {
    const std::vector<std::string> m = motifs_of("4k3/8/5n2/7q/R7/8/4B3/6K1 w - - 0 1", "a4e4 f6e4 e2h5");
    CHECK(has(m, "deflection@0:e4,h5"));
    CHECK_FALSE(has(m, "hanging_piece"));
    CHECK_FALSE(has(m, "attraction"));
    // A check that only drives the king off a square it guarded, mate there without a capture, is a mating
    // pattern, not a deflection (Lichess 002p5: Nd5 Qh7+ Kf8 Qh8#).
    const std::vector<std::string> mate =
        motifs_of("r1bqr1k1/pp1nbpp1/2p2n2/6P1/2BP4/P7/1PQNNPP1/R3K2R b KQ - 0 13", "f6d5 c2h7 g8f8 h7h8");
    CHECK(has(mate, "mate@3"));
    CHECK_FALSE(has(mate, "deflection"));
    // A quiet capture that is not taken back on its square deflects nothing.
    CHECK_FALSE(has(motifs_of("4k3/p7/5n2/7q/R7/8/4B3/6K1 w - - 0 1", "a4a7 e8d8 e2h5"), "deflection"));
    // A check deflects the king from g7 (Lichess puzzle 002Mm): Qh8+ Ke7 Qxg7#.
    CHECK(has(motifs_of("rn1qr1k1/ppp3pQ/3p1pP1/3Pp3/2P1P3/8/PP3PP1/R1B1K3 b Q - 2 16", "g8f8 h7h8 f8e7 h8g7"),
              "deflection@1:h8,g7"));
}

TEST_CASE("attraction: the king takes the sacrifice and is checked on its new square") {
    const std::vector<std::string> m = motifs_of("3q2k1/8/8/4N3/8/8/8/6KR w - - 0 1", "h1h8 g8h8 e5f7 h8g8 f7d8");
    CHECK(has(m, "attraction@0:h8"));
    CHECK(has(m, "fork@2:f7,d8,h8"));
    // A king that takes the sacrifice is attracted, not deflected.
    CHECK_FALSE(has(m, "deflection"));
}

TEST_CASE("trapped piece: attacked, and every square it can reach is lost") {
    CHECK(has(motifs_of("k7/8/8/8/8/8/8/5K1n w - - 0 1", "f1g2 a8b8 g2h1"), "trapped_piece@0:h1"));
    // Already attacked before the move: the piece was simply lost, the move did not trap it.
    CHECK_FALSE(has(motifs_of("k7/8/8/8/8/8/P5K1/7n w - - 0 1", "a2a3 a8b8 g2h1"), "trapped_piece"));
    // Not taken at the next move: not reported.
    CHECK_FALSE(has(motifs_of("k7/8/8/8/8/8/8/5K1n w - - 0 1", "f1g2 a8b8 g2g1"), "trapped_piece"));
    // The bishop on e5 guards g3, so the knight has a way out.
    CHECK_FALSE(has(motifs_of("k7/8/8/4b3/8/8/8/5K1n w - - 0 1", "f1g2 a8b8 g2h1"), "trapped_piece"));
}

TEST_CASE("mates: back-rank and smothered patterns") {
    CHECK(motifs_of("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1", "a1a8") ==
          std::vector<std::string>{"mate@0:g8,a8", "back_rank_mate@0:g8,a8"});
    CHECK(motifs_of("6rk/6pp/7N/8/8/8/8/6K1 w - - 0 1", "h6f7") ==
          std::vector<std::string>{"mate@0:h8,f7", "smothered_mate@0:h8,f7"});
    // f7 is free (only covered by the bishop): the king is not walled in by its own pieces.
    CHECK(motifs_of("6k1/6pp/6B1/8/8/8/8/R5K1 w - - 0 1", "a1a8") == std::vector<std::string>{"mate@0:g8,a8"});
    // The queen mates next to the king (supported by the rook): not a back-rank mate.
    CHECK(motifs_of("6k1/6pp/8/8/5Q2/8/8/5RK1 w - - 0 1", "f4f8") == std::vector<std::string>{"mate@0:g8,f8"});
    // A rook mate along a file is not a back-rank mate.
    CHECK(motifs_of("k7/2K5/8/8/8/8/8/7R w - - 0 1", "h1a1") == std::vector<std::string>{"mate@0:a8,a1"});
}

TEST_CASE("intermezzo: a check before the recapture") {
    // ...Nxd5 Qa8+ Kh7 Rxd5: White first checks, then takes back on d5.
    const std::vector<std::string> m = motifs_of("6k1/5pp1/5n2/3B4/8/8/8/Q2R2K1 b - - 0 1", "f6d5 a1a8 g8h7 d1d5");
    CHECK(has(m, "intermezzo@1:a8,d5"));
    // The plain recapture is no intermezzo.
    CHECK_FALSE(has(motifs_of("6k1/5pp1/5n2/3B4/8/8/8/Q2R2K1 b - - 0 1", "f6d5 d1d5"), "intermezzo"));
    // Only as S's first move: deeper it is part of the combination (Lichess 009hH, ...Nf3 Rxe7 Nd4+ cxd4 Rxe7).
    CHECK_FALSE(has(motifs_of("k3r3/p3q3/1pp5/3pnB2/1P1Q4/1KPP4/P4R2/8 w - - 0 41", "f2e2 e5f3 e2e7 f3d4 c3d4 e8e7"),
                    "intermezzo"));
    // Only when S could take back at once: g7xh6 is pinned (Lichess 00HzX: Rxh6 Qc1+ Kh2 Qxh6).
    CHECK_FALSE(
        has(motifs_of("4r1k1/5pp1/2R4p/1p6/8/1PP3QP/2q2PP1/6K1 w - - 0 29", "c6h6 c2c1 g1h2 c1h6"), "intermezzo"));
    // A quiet check that E takes is a deflection, not an intermezzo (Lichess 00Zit: Qxg4 Nf3+ Nxf3 Qxg4).
    CHECK_FALSE(
        has(motifs_of("r3kb1r/ppp2pp1/3p4/1P2p3/2P3pn/2N1P2q/PB1P1P1N/R2Q1RK1 w kq - 0 15", "d1g4 h4f3 h2f3 h3g4"),
            "intermezzo"));
    // The take-back must be S's next move (Lichess 00hxr: Bxg7 Qh5 Qd1 Qxd1 Rxd1 Kxg7).
    CHECK_FALSE(
        has(motifs_of("r4rk1/pp3ppp/4p3/3pB1qB/Q1p5/2PbP3/PP1N1P1P/R3K2R w KQ - 0 15", "e5g7 g5h5 a4d1 h5d1 a1d1 g8g7"),
            "intermezzo"));
}

TEST_CASE("x-ray: the recapturing piece stood between the slider and the square") {
    // Lichess 0hcSy: ...Qxf1+ Rxf1 Rxf1#: the rook on f8 attacked f1 through the white rook on f7.
    const std::vector<std::string> m =
        motifs_of("5rk1/2Q2ppp/pp2r3/2p2R2/2PpP3/3q4/PP4PP/5R1K w - - 0 24", "f5f7 d3f1 f7f1 f8f1");
    CHECK(has(m, "x_ray@1:f8,f1,f7"));
    // Doubled rooks are no x-ray: the rook that takes back came from a8, not from between d1 and d8.
    CHECK_FALSE(has(motifs_of("r2r2k1/5ppp/8/8/8/8/3R4/3R2K1 w - - 0 1", "d2d8 a8d8 d1d8"), "x_ray"));
}

TEST_CASE("overloaded defender: one piece guards two, a sacrifice on one wins the other") {
    // Lichess 0lhYf: ...Kf7 Rxe8 Kxe8 Qxe6: the king guarded both e8 and the rook on e6.
    const std::vector<std::string> m =
        motifs_of("3Rb1k1/2q3pp/4r3/pp1Q4/2p5/2P4P/PP3PP1/6K1 b - - 1 33", "g8f7 d8e8 f7e8 d5e6");
    CHECK(has(m, "overloaded_defender@1:f7,e8,e6"));
    // A plain trade is not the point (Lichess 0Iy6k: Rxc8 Qxc8 Bxa5).
    CHECK_FALSE(
        has(motifs_of("2rq1rk1/5ppp/p1nbpn2/1p1p4/3P1P2/P3PB2/1P1BN1PP/2RQ1RK1 b - - 0 14", "c6a5 c1c8 d8c8 d2a5"),
            "overloaded_defender"));
}

TEST_CASE("motifs are colour symmetric") {
    const std::vector<std::pair<std::string, std::string>> cases = {
        {"r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1", "b5c7 e8e7 c7a8"},
        {"4k3/3q4/8/8/4N3/8/8/K3R3 w - - 0 1", "e4c5 e8d8 c5d7 d8d7"},
        {"3q2k1/8/8/4N3/8/8/8/6KR w - - 0 1", "h1h8 g8h8 e5f7 h8g8 f7d8"},
        {"6rk/6pp/7N/8/8/8/8/6K1 w - - 0 1", "h6f7"},
        {"4k3/8/5n2/7q/R7/8/4B3/6K1 w - - 0 1", "a4e4 f6e4 e2h5"},
    };
    for (const auto& [fen, line] : cases) {
        std::vector<std::string> mirrored;
        for (const std::string& m : motifs_of(fen, line)) mirrored.push_back(mirror_squares(m));
        CHECK(motifs_of(mirror_fen(fen), mirror_squares(line)) == mirrored);
    }
}

TEST_CASE("only the first plies are examined and an empty line has no motifs") {
    CHECK(detect_motifs(Board("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1"), {}).empty());
    // A mate after more than MOTIF_MAX_PLIES plies is not reported.
    const std::string fen = "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1";
    std::string shuffle;
    for (int i = 0; i < MOTIF_MAX_PLIES / 4; ++i) shuffle += "g1h1 g8h8 h1g1 h8g8 ";
    CHECK(motifs_of(fen, shuffle + "a1a8").empty());
    CHECK(motifs_of(fen, "g1h1 g8h8 h1g1 h8g8 a1a8") ==
          std::vector<std::string>{"mate@4:g8,a8", "back_rank_mate@4:g8,a8"});
}
