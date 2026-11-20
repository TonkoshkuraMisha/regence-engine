"""Milestone 5: coach interpreter — classification, root causes and Russian explanations on real positions."""

from __future__ import annotations

import re

import pytest

from regence_sdk import EngineClient
from regence_sdk.coach_interpreter import (
    CoachInterpreter,
    classify_move,
    format_pawns,
    join_ru,
    ru_plural,
    win_probability,
)
from regence_sdk.schemas import Candidate, MoveClassification, MoveExplanation

SCANDINAVIAN = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"  # after 1.e4 d5 2.exd5 Qxd5 3.Nc3
SCHOLAR = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"  # 4.Qxf7# is on the board
BACK_RANK = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
# Positional fixtures: each motif dominates the played-vs-best leaf difference at every depth from 7 to 10,
# and at depth 8 also with the M9 history heuristics, so the expected explanation does not hinge on the
# shape of one particular search tree.
QUIET_MIDDLEGAME = "r2q1rk1/pp1nbppp/2p1p3/3pPb2/3P4/2P2N2/PP2BPPP/R1BQ1RK1 w - - 0 9"  # 9.Bd3 is best at depths 6-12
# Black has just taken a knight on c3: 1.Bxc3 keeps the queenside pawns together, 1.bxc3 isolates a2 and leaves
# doubled, isolated c-pawns. The explanation is the same at depths 7-12 with every M9 search change so far.
RECAPTURE_CHOICE = "6k1/pp3ppp/2p1pn2/8/8/2b1PN2/PPPB1PPP/6K1 w - - 0 1"
# Queen and bishop battery on the long diagonal: 1.g4? strips the king (1...Nxg4 2.f3 Qh4 with a lasting attack).
LONG_DIAGONAL = "r4rk1/pb2qppp/1p2pn2/2p5/2PP4/P1QBP3/5PPP/R4RK1 w - - 0 15"

DEPTH = 8


# --------------------------------------------------------------------------- pure helpers
def test_win_probability_model() -> None:
    assert win_probability(0) == pytest.approx(50.0)
    for cp in (35, 120, 400, 1500):
        assert win_probability(cp) + win_probability(-cp) == pytest.approx(100.0)
        assert win_probability(cp) > win_probability(cp - 10)
    assert win_probability(2000) > 99.9


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (1, "ход"),
        (2, "хода"),
        (4, "хода"),
        (5, "ходов"),
        (11, "ходов"),
        (12, "ходов"),
        (21, "ход"),
        (22, "хода"),
        (25, "ходов"),
        (101, "ход"),
        (111, "ходов"),
        (0, "ходов"),
    ],
)
def test_russian_plural(n: int, expected: str) -> None:
    assert ru_plural(n, ("ход", "хода", "ходов")) == expected


def test_russian_formatting_helpers() -> None:
    assert format_pawns(812) == "8,1 пешки"
    assert format_pawns(35) == "0,3 пешки"
    assert join_ru(["ферзя"]) == "ферзя"
    assert join_ru(["ферзя", "коня"]) == "ферзя и коня"
    assert join_ru(["ферзя", "коня", "2 пешки"]) == "ферзя, коня и 2 пешки"


def _cand(normalized: int, mate: int | None = None) -> Candidate:
    score = normalized if mate is None else (10000 - mate if mate > 0 else -10000 - mate)
    return Candidate(
        move="e2e4", san="e4", score_cp=score, mate=mate, normalized_cp=normalized, depth=8, pv=["e2e4"], pv_san=["e4"]
    )


def _played_for_loss(best_cp: int, wp_loss: float) -> int:
    """Smallest played score (cp) whose expected-score loss vs ``best_cp`` is at most ``wp_loss``."""
    target = win_probability(best_cp) - wp_loss
    lo, hi = -3000, best_cp
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if win_probability(mid) >= target:
            hi = mid
        else:
            lo = mid
    return hi


@pytest.mark.parametrize(
    ("wp_loss", "expected"),
    [
        (1.0, MoveClassification.EXCELLENT),
        (3.0, MoveClassification.GOOD),
        (7.0, MoveClassification.GOOD),  # 5..10 is folded into "good" (ARCHITECTURE §7)
        (12.0, MoveClassification.INACCURACY),
        (22.0, MoveClassification.MISTAKE),
        (35.0, MoveClassification.BLUNDER),
    ],
)
def test_classification_bands(wp_loss: float, expected: MoveClassification) -> None:
    played_cp = _played_for_loss(0, wp_loss)
    cls, loss = classify_move(is_best=False, delta_cp=-played_cp, best=_cand(0), played=_cand(played_cp))
    assert loss == pytest.approx(wp_loss, abs=0.2)
    assert cls == expected


def test_best_move_and_zero_delta_are_best() -> None:
    assert classify_move(is_best=True, delta_cp=0, best=_cand(30), played=_cand(30))[0] == MoveClassification.BEST
    assert classify_move(is_best=False, delta_cp=0, best=_cand(30), played=_cand(30))[0] == MoveClassification.BEST


def test_centipawn_floor_makes_large_losses_at_least_mistakes() -> None:
    # +1500 -> +1250 barely changes the expected score, but 250 cp is still a mistake.
    cls, loss = classify_move(is_best=False, delta_cp=250, best=_cand(1500), played=_cand(1250))
    assert loss < 2.0
    assert cls == MoveClassification.MISTAKE


def test_mate_overrides() -> None:
    allows_mate = classify_move(is_best=False, delta_cp=2100, best=_cand(100), played=_cand(-1998, mate=-2))
    assert allows_mate[0] == MoveClassification.BLUNDER
    missed_mate_level = classify_move(is_best=False, delta_cp=1999, best=_cand(1999, mate=1), played=_cand(0))
    assert missed_mate_level[0] == MoveClassification.BLUNDER
    missed_mate_winning = classify_move(is_best=False, delta_cp=1399, best=_cand(1999, mate=1), played=_cand(600))
    assert missed_mate_winning[0] == MoveClassification.MISTAKE
    slower_mate = classify_move(is_best=False, delta_cp=2, best=_cand(1999, mate=1), played=_cand(1997, mate=3))
    assert slower_mate[0] == MoveClassification.EXCELLENT


# --------------------------------------------------------------------------- Russian text
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)


def _assert_russian(text: str, sans: list[str]) -> None:
    """Russian prose: Cyrillic present, and no Latin letters outside move notation."""
    assert _CYRILLIC.search(text), text
    stripped = text
    for san in sorted(set(sans), key=len, reverse=True):
        stripped = stripped.replace(san, "")
    assert not re.search(r"[A-Za-z]", stripped), (text, stripped)


def _assert_all_russian(e: MoveExplanation) -> None:
    sans = [*e.best_line_san, *e.played_line_san, e.best_san, e.played_san]
    _assert_russian(e.summary, sans)
    for insight in e.insights:
        _assert_russian(insight.message, sans)


async def _explain(engine: EngineClient, fen: str, move: str) -> MoveExplanation:
    raw = await engine.analyze_move(move, fen, depth=DEPTH, multipv=3)
    e = CoachInterpreter().interpret(raw)
    # The verdict is a faithful view of the engine data.
    assert e.term_deltas == raw.delta_trace.terms
    assert e.delta_cp == raw.delta_cp
    assert e.best_move == raw.best.move
    assert e.played_move == move
    assert e.best_line_san == raw.best.pv_san
    _assert_all_russian(e)
    return e


# --------------------------------------------------------------------------- real positions
async def test_blunder_hanging_queen(engine: EngineClient) -> None:
    # 3...Qe4+?? 4.Nxe4: the queen is simply lost.
    e = await _explain(engine, SCANDINAVIAN, "d5e4")
    assert e.classification == MoveClassification.BLUNDER
    assert e.motif == "tactical"
    assert e.delta_cp >= 700
    assert e.insights[0].term == "material"
    assert e.insights[0].category == "tactical"
    assert "теряете ферзя" in e.insights[0].message
    assert e.summary.startswith("Qe4+ — грубая ошибка: на ")
    assert "ферзя" in e.summary
    assert e.best_san in e.summary


async def test_missed_mate_in_one(engine: EngineClient) -> None:
    # 4.d3?? misses Qxf7# (and leaves the queen en prise to ...Nxh5).
    e = await _explain(engine, SCHOLAR, "d2d3")
    assert e.classification == MoveClassification.BLUNDER
    assert e.best_san == "Qxf7#"
    assert e.best_mate == 1
    assert e.motif == "tactical"
    assert e.insights[0].term == "mate"
    assert "Вы упустили форсированный мат в 1 ход: Qxf7#" in e.insights[0].message
    assert e.summary == f"d3 — грубая ошибка. {e.insights[0].message}"


async def test_missed_mate_while_winning_is_a_mistake(engine: EngineClient) -> None:
    e = await _explain(engine, BACK_RANK, "h2h3")
    assert e.classification == MoveClassification.MISTAKE  # still a rook up, but Rd8# was mate
    assert "мат в 1 ход: Rd8#" in e.summary


async def test_best_move_mate(engine: EngineClient) -> None:
    e = await _explain(engine, SCHOLAR, "h5f7")
    assert e.classification == MoveClassification.BEST
    assert e.motif == "none"
    assert e.insights == []
    assert e.delta_cp == 0
    assert e.win_prob_loss == 0.0
    assert e.summary == "Qxf7# — лучший ход: он ведёт к мату в 1 ход."


async def test_best_quiet_move(engine: EngineClient) -> None:
    raw = await engine.analyze_move("e2d3", QUIET_MIDDLEGAME, depth=DEPTH, multipv=3)
    assert raw.is_best  # Bd3 is the engine's choice at this depth
    e = CoachInterpreter().interpret(raw)
    assert e.classification == MoveClassification.BEST
    assert e.summary == "Bd3 — лучший ход."


async def test_positional_mistake_pawn_structure(engine: EngineClient) -> None:
    # 1.bxc3 wins the same material as 1.Bxc3 but leaves White with an isolated a-pawn and doubled c-pawns.
    e = await _explain(engine, RECAPTURE_CHOICE, "b2c3")
    assert e.classification != MoveClassification.BEST
    assert e.motif == "positional"
    assert e.insights[0].term == "pawn_structure"
    assert e.insights[0].category == "positional"
    assert e.insights[0].message == "bxc3 создаёт в вашем лагере изолированную пешку."
    assert e.summary.startswith(f"bxc3 — {e.classification.label_ru}: на ")
    assert "слабее, чем Bxc3" in e.summary


async def test_positional_mistake_king_shelter(engine: EngineClient) -> None:
    # 1.g4? opens the castled king to the queen and bishop battery on the long diagonal.
    e = await _explain(engine, LONG_DIAGONAL, "g2g4")
    assert e.classification != MoveClassification.BEST
    assert e.motif == "positional"
    assert e.term_deltas["king_safety"] < 0
    assert e.insights[0].term == "king_safety"
    assert e.insights[0].message == "g4 ослабляет пешечное прикрытие вашего короля."
    assert "ослабляет пешечное прикрытие вашего короля" in e.summary


async def test_root_causes_are_ranked_by_loss(engine: EngineClient) -> None:
    e = await _explain(engine, SCANDINAVIAN, "d5e4")
    term_insights = [i for i in e.insights if i.term != "mate"]
    assert 1 <= len(term_insights) <= 3
    impacts = [i.impact_cp for i in term_insights]
    assert impacts == sorted(impacts)
    assert all(i.impact_cp <= -15 for i in term_insights)
    assert all(i.term != "tempo" for i in term_insights)
    assert all(i.impact_cp == e.term_deltas[i.term] for i in term_insights)


async def test_explain_move_convenience(engine: EngineClient) -> None:
    e = await CoachInterpreter().explain_move(engine, "d5e4", SCANDINAVIAN, depth=6)
    assert e.classification == MoveClassification.BLUNDER
    assert e.depth >= 1
