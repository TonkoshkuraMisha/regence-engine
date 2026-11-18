"""Milestone 2: explainable HCE (`eval_json` / EvalTrace) — symmetry, exactness, features, personality maths."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from regence_sdk import TERM_NAMES, EngineClient, EngineCommandError, EvalTrace
from regence_sdk.engine_client import NO_WINDOW_FLAGS
from regence_sdk.fen import mirror_fen

STARTPOS = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"

# 16 curated positions (openings, middlegames, endgames, EP, castling) + 34 seeded
# random walks through legal moves (seeds 1..34 from startpos/Kiwipete).
FEN_CORPUS: list[str] = [
    STARTPOS,
    KIWIPETE,
    "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2",
    "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",
    "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4",
    "r1bq1rk1/pp2bppp/2n1pn2/2pp4/2PP4/2N1PN2/PP2BPPP/R2QKB1R w KQ - 0 8",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
    "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
    "6k1/5ppp/8/8/6nq/8/5PPP/6K1 w - - 0 1",
    "8/8/4k3/8/2PK4/8/8/8 b - - 0 1",
    "8/5k2/8/3R4/8/8/5r2/3K4 w - - 0 1",
    "4k3/8/8/8/8/8/8/4K2Q w - - 0 1",
    "2r3k1/5ppp/p3p3/1p1nP3/3P4/P4N2/1P3PPP/2R3K1 b - - 0 25",
    "8/8/8/8/8/8/8/K6k w - - 0 1",
    "r2q1bkr/p2p1p1n/6N1/2pPp3/np2PQ2/N4P1p/PPPBb1PP/1R1K1B1R w - - 2 11",
    "rnbqkbnr/p2pppp1/8/1pp4p/4P3/N4N2/PPPP1PPP/R1BQKB1R w KQkq - 0 4",
    "r1nk1r2/p2pq1Rn/b1pNpp2/3P2N1/PpB1p3/8/1PPB1P1b/R2K4 w - - 2 16",
    "r3k1n1/p2p4/bqp1p1pr/1p3pBp/PP1P4/RP2P1PN/5PQP/1N2KB1R w Kq - 0 16",
    "2rk1q1r/p2p1p2/b3Pn1b/6B1/n3P1P1/P1P2Q1p/2P2PNP/RK1B3R b - - 2 23",
    "1nb1kbnr/rpp1p1pp/5p2/p2pq3/P2P1N1P/1P6/2P1PPP1/RNBQKB1R w KQk - 1 7",
    "2b2r1b/2pp3k/8/2qP1ppn/PrP3NP/Pp1KB3/2B2N2/R7 w - - 0 31",
    "rn1k1bnr/3pp2p/pq6/1pp1P1p1/QP1P1N2/2P2P2/P2BB1bP/RN2K2R w KQ - 1 16",
    "2k5/3p4/4B3/8/6PP/8/N1Pb1p2/1N1K1n2 w - - 2 51",
    "rnbqkbnr/1pppp2p/5pp1/p7/5P2/2P4P/PP1PP1P1/RNBQKBNR w KQkq - 0 4",
    "8/n2P1k2/2b3p1/4pr2/P3pb2/B1PNP3/q1R5/R2K4 w - - 6 51",
    "1n2n3/1P2b2k/1r3p2/p3p1PN/PPQNb1PP/5R2/3B4/3K1B2 w - - 3 51",
    "5Q2/p2b2bk/1r2p1p1/8/n2B1P2/q1pp3P/RPP4P/2K4R b - - 6 23",
    "rnbqkb1r/pp4pp/2p1pp2/2Pp3P/4n3/Q7/PP1PPPP1/RNB1KBNR w KQkq - 0 7",
    "r3qk2/BbppNp2/4Pnrb/3P4/P7/2p1Q2p/1PP2P1P/R2K1B1R w - - 0 16",
    "Q5nr/r5kp/B5P1/Pp1Pp1N1/1b3P2/2B1P2b/R2K3P/1N4R1 w - - 1 31",
    "rk6/2p5/p1b5/P2n4/1P2P1pP/6P1/8/2B2Kr1 w - - 11 66",
    "rn2k1nr/p3ppbR/q2p4/1p4P1/3p4/2NP3b/PPP1PPP1/RQ2KBN1 w Qkq - 2 11",
    "2r1k2r/p2p1pb1/bnpqpQN1/3P4/1p2P3/2N4p/PPPB1PPP/R2BK2R w KQk - 2 4",
    "r1b1kbnr/p2pp1p1/7q/1pB4p/1n2Pp2/P1PP4/1P2BPPP/RN1QK1NR w KQkq - 1 11",
    "3r1k2/p3qp2/2pppnpr/1b1n4/1pBNP3/5N1p/PPPBKPPP/1R5R w - - 6 11",
    "1nbqkbnr/3pp3/2r2pp1/ppp4p/1PP2PPP/2N5/PBQPP3/2KR1BNR w k - 0 11",
    "3r3k/1b1p2b1/pnr3qN/2p2pp1/2P1p3/pP3PPp/3B1K1P/1RR5 b - - 9 23",
    "r3kb2/3bq2Q/5R2/nB2P1p1/1Pp5/P1PP2PP/R1nB1K2/1NN5 w - - 11 41",
    "7r/pnN2pk1/8/1np1pBB1/3R4/8/PpPK4/2RN4 w - - 5 41",
    "rn1q1br1/3k2p1/b1pppP1n/1p4Np/Pp4QP/2P5/1B1P1PP1/RN2KR2 w Q - 1 16",
    "8/4q3/p1PP3k/P2N2p1/1R4B1/3K1P1p/1P3R1P/4b3 w - - 0 51",
    "r1b1kb1r/p1p1qppp/1pnp3n/4p3/1PP5/5N1P/P2PPPP1/RNBQKB1R w KQkq - 0 7",
    "8/1r1N1n2/3k4/P1p2P2/K1P5/6pP/8/6N1 w - - 12 66",
    "B7/3Q4/3P4/p3k3/1pP4P/1p5n/RPr5/2K5 w - - 7 66",
    "2r1k2r/p1pNqpb1/b3pnp1/3P4/2n1P3/1pN2Q1p/PPPBBPPP/R4KR1 w k - 0 4",
    "r2qkbnr/1p2pppp/p1p1b3/3p4/1n5P/1PPPP3/P2Q1PP1/RNB1KBNR w KQkq - 1 7",
    "3rknQN/p2p2b1/B2qpp2/2pn4/1p2P2r/2N2P1p/PPP3PP/R1BKR3 w - - 5 11",
    "1n6/8/8/p1k5/5p1P/1bb5/7K/4N3 w - - 4 66",
]

WEIGHT_OPTIONS = {
    "material": "W_Material",
    "psqt": "W_PSQT",
    "pawn_structure": "W_PawnStructure",
    "mobility": "W_Mobility",
    "king_safety": "W_KingSafety",
    "threats": "W_Threats",
    "space_and_outposts": "W_Space",
    "tempo": "W_Tempo",
}


def _trunc_div(a: int, b: int) -> int:
    """C++ integer division (truncation toward zero)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def _taper(mg: int, eg: int, phase: int) -> int:
    return _trunc_div(mg * phase + eg * (24 - phase), 24)


def _feat(trace: EvalTrace, name: str, side: str = "white") -> int:
    return trace.feature(name, "white" if side == "white" else "black")


# --------------------------------------------------------------------------- FEN mirror utility
def test_corpus_has_50_distinct_positions() -> None:
    assert len(FEN_CORPUS) == 50
    assert len(set(FEN_CORPUS)) == 50


@pytest.mark.parametrize(
    ("fen", "expected"),
    [
        (STARTPOS, "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 1"),
        (
            "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2",
            "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 2",
        ),
        ("4k3/8/8/8/8/8/8/R3K2R w KQ - 3 40", "r3k2r/8/8/8/8/8/8/4K3 b kq - 3 40"),
        ("r3k3/8/8/8/8/8/8/4K3 b q - 0 1", "4k3/8/8/8/8/8/8/R3K3 w Q - 0 1"),
        ("8/8/8/8/8/8/8/K6k w - -", "k6K/8/8/8/8/8/8/8 b - -"),
        ("4k3/8/8/8/8/8/8/4K3 w Kq - 0 1", "4k3/8/8/8/8/8/8/4K3 b Qk - 0 1"),
    ],
)
def test_mirror_fen_examples(fen: str, expected: str) -> None:
    assert mirror_fen(fen) == expected


@pytest.mark.parametrize("fen", FEN_CORPUS[:20])
def test_mirror_fen_is_an_involution(fen: str) -> None:
    assert mirror_fen(mirror_fen(fen)) == fen


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "8/8/8 w - - 0 1",  # 3 ranks
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR x KQkq - 0 1",  # bad side to move
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq e4 0 1",  # EP square on rank 4
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNX w KQkq - 0 1",  # bad piece letter
    ],
)
def test_mirror_fen_rejects_malformed_input(bad: str) -> None:
    with pytest.raises(ValueError, match="FEN"):
        mirror_fen(bad)


# --------------------------------------------------------------------------- protocol
async def test_eval_json_schema_and_term_names(engine: EngineClient) -> None:
    trace = await engine.eval_json(KIWIPETE)
    assert trace.fen == KIWIPETE
    assert trace.side_to_move == "white"
    assert tuple(trace.terms) == TERM_NAMES
    assert TERM_NAMES[6] == "space_and_outposts"
    assert set(trace.features) == {"white", "black"}
    assert set(trace.features["white"]) == set(trace.features["black"])
    assert len(trace.features["white"]) == 23


def test_trace_alias_still_answers(engine_path: Path) -> None:
    proc = subprocess.run(
        [str(engine_path)],
        input="position startpos\ntrace\neval_json\n",
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        creationflags=NO_WINDOW_FLAGS,
    )
    lines = proc.stdout.splitlines()
    assert lines[0].startswith('trace {"fen":')
    assert lines[1].startswith('eval_json {"fen":')
    assert lines[0][len("trace ") :] == lines[1][len("eval_json ") :]


async def test_eval_json_rejects_unknown_argument(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="eval_json"):
        await engine._json_command("eval_json bogus", "eval_json")


# --------------------------------------------------------------------------- invariants over the corpus
@pytest.mark.parametrize("fen", FEN_CORPUS)
async def test_mirror_symmetry(engine: EngineClient, fen: str) -> None:
    original = await engine.eval_json(fen)
    mirrored = await engine.eval_json(mirror_fen(fen))
    assert mirrored.total == -original.total
    assert mirrored.total_stm == original.total_stm
    assert mirrored.phase == original.phase
    for term in TERM_NAMES:
        assert mirrored.terms[term].cp == -original.terms[term].cp, term
        assert mirrored.terms[term].white == original.terms[term].black, term
        assert mirrored.terms[term].black == original.terms[term].white, term
    assert mirrored.features["white"] == original.features["black"]
    assert mirrored.features["black"] == original.features["white"]


@pytest.mark.parametrize("fen", FEN_CORPUS)
async def test_exact_decomposition(engine: EngineClient, fen: str) -> None:
    trace = await engine.eval_json(fen)
    assert trace.total == sum(t.cp for t in trace.terms.values())
    assert trace.total_stm == (trace.total if trace.side_to_move == "white" else -trace.total)
    for name, term in trace.terms.items():
        # cp is the taper of the (neutral) white-minus-black difference.
        expected = _taper(term.white.mg - term.black.mg, term.white.eg - term.black.eg, trace.phase)
        assert term.cp == expected, name


# --------------------------------------------------------------------------- material / phase sanity
async def test_startpos_is_tempo_only(engine: EngineClient) -> None:
    trace = await engine.eval_json(STARTPOS)
    assert trace.phase == 24
    assert {t: trace.terms[t].cp for t in TERM_NAMES if t != "tempo"} == dict.fromkeys(TERM_NAMES[:-1], 0)
    assert trace.terms["tempo"].cp == 18
    assert trace.total == 18
    assert _feat(trace, "bishop_pair") == _feat(trace, "bishop_pair", "black") == 1


async def test_extra_queen_is_worth_about_nine_pawns(engine: EngineClient) -> None:
    trace = await engine.eval_json("rnb1kbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
    assert 900 <= trace.terms["material"].cp <= 1100
    assert trace.total > 800
    assert trace.phase == 20


@pytest.mark.parametrize(
    ("fen", "phase"),
    [
        ("8/8/4k3/8/8/4K3/8/8 w - - 0 1", 0),
        ("4k3/8/8/8/8/8/8/3QK3 w - - 0 1", 4),
        ("4k3/8/8/8/8/8/8/R2QK2R w - - 0 1", 8),
        ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", 24),
        ("q3k3/8/8/8/8/8/8/QQQQK3 w - - 0 1", 20),
        ("qqq1k3/8/8/8/8/8/8/QQQQK3 w - - 0 1", 24),  # 7 queens = 28, clamped at 24
    ],
)
async def test_phase(engine: EngineClient, fen: str, phase: int) -> None:
    assert (await engine.eval_json(fen)).phase == phase


async def test_bishop_pair_feature_and_bonus(engine: EngineClient) -> None:
    trace = await engine.eval_json("rn1qkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
    assert _feat(trace, "bishop_pair") == 1
    assert _feat(trace, "bishop_pair", "black") == 0
    material = trace.terms["material"]
    # White: identical army + one more bishop (365, 297) + pair bonus (30, 50).
    assert material.white.mg - material.black.mg == 365 + 30
    assert material.white.eg - material.black.eg == 297 + 50


# --------------------------------------------------------------------------- pawn structure
async def test_doubled_and_isolated_pawns(engine: EngineClient) -> None:
    trace = await engine.eval_json("4k3/8/8/8/8/4P3/P3P3/4K3 w - - 0 1")
    assert _feat(trace, "doubled_pawns") == 1
    assert _feat(trace, "isolated_pawns") == 3
    assert _feat(trace, "doubled_pawns", "black") == 0
    assert _feat(trace, "passed_pawns") == 3  # Black has no pawns at all


async def test_passed_pawn_detection(engine: EngineClient) -> None:
    free = await engine.eval_json("4k3/8/8/P7/8/8/8/4K3 w - - 0 1")
    assert _feat(free, "passed_pawns") == 1
    blocked = await engine.eval_json("4k3/8/p7/P7/8/8/8/4K3 w - - 0 1")
    assert _feat(blocked, "passed_pawns") == 0
    guarded = await engine.eval_json("4k3/1p6/8/P7/8/8/8/4K3 w - - 0 1")
    assert _feat(guarded, "passed_pawns") == 0  # b7 can still capture/stop a5
    assert _feat(guarded, "passed_pawns", "black") == 0  # ...and a5 is ahead of b7 from Black's side
    # A more advanced passer is worth more in the endgame.
    far = await engine.eval_json("4k3/P7/8/8/8/8/8/4K3 w - - 0 1")
    assert far.terms["pawn_structure"].white.eg > free.terms["pawn_structure"].white.eg


async def test_connected_pawns_phalanx_and_support(engine: EngineClient) -> None:
    phalanx = await engine.eval_json("4k3/8/8/8/3PP3/8/8/4K3 w - - 0 1")
    assert _feat(phalanx, "connected_pawns") == 2
    assert _feat(phalanx, "isolated_pawns") == 0
    chain = await engine.eval_json("4k3/8/8/8/4P3/3P4/8/4K3 w - - 0 1")
    assert _feat(chain, "connected_pawns") == 1  # e4 defended by d3


async def test_backward_pawn(engine: EngineClient) -> None:
    trace = await engine.eval_json("4k3/8/8/2p5/4P3/3P4/8/4K3 w - - 0 1")
    assert _feat(trace, "backward_pawns") == 1  # d3: no support, d4 hit by c5
    assert _feat(trace, "backward_pawns", "black") == 0


# --------------------------------------------------------------------------- threats
async def test_hanging_piece(engine: EngineClient) -> None:
    loose = await engine.eval_json("4k3/8/8/R3n3/8/8/8/4K3 w - - 0 1")
    assert _feat(loose, "hanging_pieces", "black") == 1
    assert _feat(loose, "hanging_pieces") == 0
    assert loose.terms["threats"].cp > 0
    defended = await engine.eval_json("4k3/8/3p4/R3n3/8/8/8/4K3 w - - 0 1")
    assert _feat(defended, "hanging_pieces", "black") == 0


async def test_pawn_and_minor_threats(engine: EngineClient) -> None:
    pawn_hit = await engine.eval_json("4k3/8/8/3n4/4P3/8/8/4K3 w - - 0 1")
    assert _feat(pawn_hit, "threatened_pieces", "black") == 1
    assert pawn_hit.terms["threats"].white.mg >= 45
    minor_on_rook = await engine.eval_json("4k3/8/8/3r4/8/2N5/8/4K3 w - - 0 1")
    assert _feat(minor_on_rook, "threatened_pieces", "black") == 1


# --------------------------------------------------------------------------- space & outposts
async def test_knight_outpost(engine: EngineClient) -> None:
    outpost = await engine.eval_json("4k3/8/8/3N4/4P3/8/8/4K3 w - - 0 1")
    assert _feat(outpost, "outposts") == 1
    contestable = await engine.eval_json("4k3/2p5/8/3N4/4P3/8/8/4K3 w - - 0 1")
    assert _feat(contestable, "outposts") == 0
    unsupported = await engine.eval_json("4k3/8/8/3N4/8/8/8/4K3 w - - 0 1")
    assert _feat(unsupported, "outposts") == 0


async def test_rook_files_and_seventh_rank(engine: EngineClient) -> None:
    files = await engine.eval_json("4k3/p7/8/8/8/8/8/R2RK3 w - - 0 1")
    assert _feat(files, "rook_open_files") == 1  # d-file
    assert _feat(files, "rook_semiopen_files") == 1  # a-file (only a black pawn)
    seventh = await engine.eval_json("4k3/R7/8/8/8/8/8/4K3 w - - 0 1")
    assert _feat(seventh, "rooks_on_seventh") == 1


async def test_central_space_grows_with_pawn_advance(engine: EngineClient) -> None:
    base = await engine.eval_json(STARTPOS)
    advanced = await engine.eval_json("rnbqkbnr/pppppppp/8/8/3PP3/8/PPP2PPP/RNBQKBNR w KQkq - 0 1")
    assert _feat(advanced, "space") > _feat(base, "space")


# --------------------------------------------------------------------------- king safety
async def test_king_shield_and_open_files(engine: EngineClient) -> None:
    full = await engine.eval_json("6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1")
    assert _feat(full, "king_shield") == 3
    assert _feat(full, "king_open_files") == 0
    holed = await engine.eval_json("6k1/5p1p/8/8/8/8/5P1P/6K1 w - - 0 1")
    assert _feat(holed, "king_shield") == 2
    assert _feat(holed, "king_open_files") == 1
    assert holed.terms["king_safety"].white.mg < full.terms["king_safety"].white.mg


async def test_king_attackers(engine: EngineClient) -> None:
    quiet = await engine.eval_json("6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1")
    attacked = await engine.eval_json("6k1/5ppp/8/8/6nq/8/5PPP/6K1 w - - 0 1")
    assert _feat(attacked, "king_attackers") == 2  # Qh4 and Ng4 hit the g1 king zone
    assert _feat(attacked, "king_attack_units") > 0
    assert _feat(quiet, "king_attackers") == 0
    assert attacked.terms["king_safety"].white.mg < quiet.terms["king_safety"].white.mg


# --------------------------------------------------------------------------- personality weighting
async def test_weighted_eval_with_neutral_personality_matches_objective(engine: EngineClient) -> None:
    for fen in FEN_CORPUS[:10]:
        assert await engine.eval_json(fen, weighted=True) == await engine.eval_json(fen)


@pytest.mark.parametrize(
    ("weights", "aggression", "caution"),
    [
        ({"mobility": 200}, 100, 100),
        ({"material": 85, "king_safety": 160, "threats": 150}, 170, 60),
        ({"pawn_structure": 140, "space_and_outposts": 0, "tempo": 300}, 60, 180),
    ],
    ids=["double-mobility", "tal-like", "petrosian-like"],
)
async def test_weighted_eval_follows_spec_formula(
    engine: EngineClient, weights: dict[str, int], aggression: int, caution: int
) -> None:
    """ARCHITECTURE §3.3 / §5.1: per-colour scaling (engine = side to move), then taper."""
    await engine.set_options({WEIGHT_OPTIONS[t]: w for t, w in weights.items()})
    await engine.set_options({"Aggression": aggression, "Caution": caution})
    for fen in [KIWIPETE, FEN_CORPUS[10], FEN_CORPUS[20], FEN_CORPUS[30], mirror_fen(FEN_CORPUS[30])]:
        objective = await engine.eval_json(fen)
        weighted = await engine.eval_json(fen, weighted=True)
        engine_side = objective.side_to_move
        for term in TERM_NAMES:
            pct = {"white": weights.get(term, 100), "black": weights.get(term, 100)}
            other = "black" if engine_side == "white" else "white"
            if term == "king_safety":
                pct[engine_side] = pct[engine_side] * caution // 100
                pct[other] = pct[other] * aggression // 100
            elif term == "threats":
                pct[engine_side] = pct[engine_side] * aggression // 100
                pct[other] = pct[other] * caution // 100
            raw = objective.terms[term]
            mg = _trunc_div(raw.white.mg * pct["white"], 100) - _trunc_div(raw.black.mg * pct["black"], 100)
            eg = _trunc_div(raw.white.eg * pct["white"], 100) - _trunc_div(raw.black.eg * pct["black"], 100)
            assert weighted.terms[term].cp == _taper(mg, eg, objective.phase), (fen, term)
            # The raw per-colour scores are reported unweighted in both modes.
            assert weighted.terms[term].white == raw.white
        assert weighted.total == sum(t.cp for t in weighted.terms.values())


async def test_doubling_mobility_weight_doubles_its_contribution(engine: EngineClient) -> None:
    objective = await engine.eval_json(KIWIPETE)
    await engine.set_option("W_Mobility", 200)
    weighted = await engine.eval_json(KIWIPETE, weighted=True)
    assert abs(weighted.terms["mobility"].cp - 2 * objective.terms["mobility"].cp) <= 1
    for term in TERM_NAMES:
        if term != "mobility":
            assert weighted.terms[term].cp == objective.terms[term].cp
    # eval_json without `weighted` stays objective regardless of the personality.
    assert await engine.eval_json(KIWIPETE) == objective
