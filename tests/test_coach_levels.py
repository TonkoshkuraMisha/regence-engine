"""Coaching by player level (ARCHITECTURE §7, M18, TODOME 13): the same judgement, fewer and plainer words."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest

from regence_sdk import CoachInterpreter, EngineClient, MoveExplanation
from regence_sdk.coach_interpreter import level_of
from regence_sdk.coach_texts import EnglishTexts, UkrainianTexts

GOLDEN = Path(__file__).parent / "data" / "coach_golden.json"
_ALL: list[dict[str, Any]] = json.loads(GOLDEN.read_text(encoding="utf-8"))["positions"]
# Every fixture, the first 40 quiet game moves (where the evaluation domains carry the explanation) and 20 puzzles.
POSITIONS = (
    [p for p in _ALL if p["source"] == "fixture"]
    + [p for p in _ALL if p["source"] == "game"][:40]
    + [p for p in _ALL if p["source"] == "puzzle"][:20]
)
LEVELS: dict[str, int | None] = {"beginner": 800, "club": 1500, "advanced": 2000, "none": None}
FORBIDDEN_UK = re.compile(r"форпост|пішаков|рухлив|мобільн|прохідн|простір|простор|напіввідкрит", re.IGNORECASE)
FORBIDDEN_EN = re.compile(r"outpost|pawn structure|pawn shield|mobility|passed pawn|passer|space|semi-open", re.I)


def test_level_bands() -> None:
    assert level_of(None) == "advanced"
    assert [level_of(e) for e in (0, 1199, 1200, 1799, 1800, 2900)] == [
        "beginner",
        "beginner",
        "club",
        "club",
        "advanced",
        "advanced",
    ]
    assert CoachInterpreter(player_elo=1199).level == "beginner"
    assert CoachInterpreter().level == "advanced"


def _texts_of(e: MoveExplanation) -> list[str]:
    return [e.summary, *(i.message for i in e.insights)]


def _facts(e: MoveExplanation) -> tuple[object, ...]:
    """What the level must not change: the judgement and the tactics."""
    tactics = [(t.motif, t.kind, t.ply, t.squares, t.pieces) for t in e.tactics]
    return (e.classification, e.motif, e.delta_cp, e.win_prob_loss, e.term_deltas, tactics)


async def test_levels_on_the_golden_set(engine: EngineClient) -> None:
    simple_phrases: set[str] = set()
    for p in POSITIONS:
        await engine.new_game()
        raw = await engine.analyze_move(p["move"], p["fen"], depth=8, multipv=3)
        uk = {name: CoachInterpreter(language="uk", player_elo=elo).interpret(raw) for name, elo in LEVELS.items()}
        en = {name: CoachInterpreter(player_elo=elo).interpret(raw) for name, elo in LEVELS.items()}
        full = uk["none"]
        assert uk["advanced"] == full, p["id"]  # no level is the advanced level, the behaviour before levels
        terms = [i.term for i in full.insights]
        mates = [t for t in terms if t == "mate"]
        for by in (uk, en):
            for name, e in by.items():
                assert _facts(e) == _facts(full), (p["id"], name)
            # Same main cause at every level, fewer causes below advanced.
            assert [i.term for i in by["beginner"].insights] == terms[:1], p["id"]
            assert [i.term for i in by["club"].insights] == (mates + [t for t in terms if t != "mate"][:2]), p["id"]
            # Same impacts: only the words change.
            assert [i.impact_cp for i in by["beginner"].insights] == [i.impact_cp for i in full.insights][:1]
        for text in _texts_of(uk["beginner"]):
            assert not FORBIDDEN_UK.search(text), (p["id"], text)
        for text in _texts_of(en["beginner"]):
            assert not FORBIDDEN_EN.search(text), (p["id"], text)
        if uk["beginner"].insights and uk["beginner"].insights[0].term != "mate":
            simple_phrases.add(uk["beginner"].insights[0].message)
            assert uk["beginner"].insights[0].message != full.insights[0].message, p["id"]
    # The plain words really are used, and not one phrase for everything.
    assert len(simple_phrases) >= 5, simple_phrases


SIMPLE = sorted(n for n, _ in inspect.getmembers(UkrainianTexts, inspect.isfunction) if n.startswith("simple_"))


def test_about_fifteen_plain_phrases_in_both_languages() -> None:
    assert 12 <= len(SIMPLE) <= 18
    english = sorted(n for n, _ in inspect.getmembers(EnglishTexts, inspect.isfunction) if n.startswith("simple_"))
    assert english == SIMPLE


@pytest.mark.parametrize("name", SIMPLE)
def test_plain_phrases_have_no_evaluation_terms(name: str) -> None:
    for texts, forbidden in ((UkrainianTexts(), FORBIDDEN_UK), (EnglishTexts(), FORBIDDEN_EN)):
        method = getattr(texts, name)
        params = list(inspect.signature(method).parameters)
        samples: dict[str, object] = {"b": "Nf3", "lost": {"knights": 1}}
        text = method(*(samples[p] for p in params))
        assert isinstance(text, str)
        assert text
        assert not forbidden.search(text), (name, text)
