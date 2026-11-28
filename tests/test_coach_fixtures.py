"""Coaching fixtures "by motif" (M15/M16): what the coach says about the golden set's fixture positions must not
depend on the search depth. Checked at every depth from 7 to 12 on facts, not on wording: the verdict, the tactic
named (motif, kind, pieces) and the main cause. The wording of the same positions is checked once, at one depth, in
test_coach_explanations.py. When a search change breaks one of these, the coach really says something else."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from regence_sdk import CoachInterpreter, EngineClient, MoveClassification, MoveExplanation

GOLDEN = Path(__file__).parent / "data" / "coach_golden.json"
DEPTHS = range(7, 13)
FIXTURES: dict[str, dict[str, Any]] = {
    p["id"]: p for p in json.loads(GOLDEN.read_text(encoding="utf-8"))["positions"] if p["source"] == "fixture"
}


async def _explain(engine: EngineClient, fixture: str, depth: int) -> MoveExplanation:
    p = FIXTURES[fixture]
    await engine.new_game()
    raw = await engine.analyze_move(p["move"], p["fen"], depth=depth, multipv=3)
    return CoachInterpreter().interpret(raw)


def test_the_golden_set_has_the_fixtures() -> None:
    assert set(FIXTURES) == {
        "fixture-scandinavian-qe4",
        "fixture-scholar-d3",
        "fixture-scholar-qxf7",
        "fixture-back-rank-h3",
        "fixture-quiet-bd3",
        "fixture-recapture-bxc3",
        "fixture-long-diagonal-g4",
    }


@pytest.mark.parametrize("depth", DEPTHS)
async def test_hanging_queen_by_motif(engine: EngineClient, depth: int) -> None:
    e = await _explain(engine, "fixture-scandinavian-qe4", depth)
    assert e.classification == MoveClassification.BLUNDER
    assert [(t.kind, t.motif, t.squares, t.pieces) for t in e.tactics] == [("allowed", "hanging_piece", ["e4"], ["q"])]
    assert e.insights[0].term == "material"


@pytest.mark.parametrize("depth", DEPTHS)
async def test_missed_mates_by_motif(engine: EngineClient, depth: int) -> None:
    scholar = await _explain(engine, "fixture-scholar-d3", depth)
    assert scholar.classification == MoveClassification.BLUNDER
    assert scholar.best_san == "Qxf7#"
    assert scholar.insights[0].term == "mate"
    back_rank = await _explain(engine, "fixture-back-rank-h3", depth)
    assert back_rank.classification == MoveClassification.MISTAKE
    assert back_rank.insights[0].term == "mate"
    assert ("missed", "back_rank_mate") in [(t.kind, t.motif) for t in back_rank.tactics]


@pytest.mark.parametrize("depth", DEPTHS)
async def test_best_and_positional_moves_by_motif(engine: EngineClient, depth: int) -> None:
    for fixture in ("fixture-scholar-qxf7", "fixture-quiet-bd3"):
        best = await _explain(engine, fixture, depth)
        assert best.classification == MoveClassification.BEST, fixture
        assert best.tactics == []
    recapture = await _explain(engine, "fixture-recapture-bxc3", depth)
    assert recapture.classification == MoveClassification.GOOD
    assert recapture.motif == "positional"
    assert recapture.tactics == []
    assert recapture.insights[0].term == "pawn_structure"


@pytest.mark.parametrize("depth", range(8, 13))
async def test_long_diagonal_is_a_mistake_from_depth_8(engine: EngineClient, depth: int) -> None:
    # The one depth-sensitive fixture: "good" at depth 7, a mistake from 8 on, with the main cause moving from king
    # safety (8-9) to material (10-12) as the attack on the opened king becomes concrete. Only the stable facts.
    e = await _explain(engine, "fixture-long-diagonal-g4", depth)
    assert e.classification == MoveClassification.MISTAKE
    assert e.insights[0].term in ("king_safety", "material")
