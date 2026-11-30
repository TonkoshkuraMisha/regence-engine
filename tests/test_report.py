"""Game report of a coached game (ARCHITECTURE §7, `regence_sdk/report.py`)."""

from __future__ import annotations

import math

import pytest

from regence_sdk import (
    CoachedGame,
    EngineClient,
    MoveClassification,
    MoveExplanation,
    PgnGame,
    PgnMove,
    coach_game,
    game_report,
    move_accuracy,
    parse_pgn,
    report_tags,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
SCHOLAR = '[Event "t"]\n[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'


def _expl(side: str, san: str, cls: MoveClassification, loss: float, delta: int) -> MoveExplanation:
    return MoveExplanation.model_validate(
        {
            "fen": START,
            "side_to_move": side,
            "depth": 6,
            "played_move": "e2e4",
            "played_san": san,
            "best_move": "e2e4",
            "best_san": "e4",
            "classification": cls,
            "motif": "none",
            "delta_cp": delta,
            "win_prob_loss": loss,
            "played_score_cp": 0,
            "best_score_cp": 0,
            "played_mate": None,
            "best_mate": None,
            "term_deltas": {},
            "insights": [],
            "summary": f"{san}: summary",
            "best_line_san": [],
            "played_line_san": [],
        }
    )


def _coached(start_fen: str | None, expls: list[MoveExplanation]) -> CoachedGame:
    tags = (("Result", "*"),) if start_fen is None else (("FEN", start_fen), ("Result", "*"))
    moves = tuple(PgnMove(san=e.played_san) for e in expls)
    return CoachedGame(
        game=PgnGame(tags=tags, moves=moves, result="*"), plies=tuple(range(len(expls))), explanations=tuple(expls)
    )


def test_move_accuracy_formula() -> None:
    assert move_accuracy(0.0) == 100.0
    assert move_accuracy(30.0) == pytest.approx(103.1668 * math.exp(-0.04354 * 30) - 3.1669)
    assert move_accuracy(1000.0) == 0.0
    assert move_accuracy(5.0) > move_accuracy(10.0)


def test_report_counts_averages_and_key_moments() -> None:
    b, i, m, x = (
        MoveClassification.BEST,
        MoveClassification.INACCURACY,
        MoveClassification.MISTAKE,
        MoveClassification.BLUNDER,
    )
    expls = [
        _expl("white", "e4", b, 0.0, 0),
        _expl("black", "e5", b, 0.0, 0),
        _expl("white", "Nf3", i, 12.0, 40),
        _expl("black", "f6", x, 35.0, 250),
        _expl("white", "Bc4", m, 22.0, 120),
        _expl("black", "Nc6", b, 0.0, 0),
    ]
    r = game_report(_coached(None, expls), language="uk")
    white, black = r.white, r.black
    assert white is not None
    assert black is not None
    assert white.moves == black.moves == 3
    assert white.counts[i] == 1
    assert white.counts[m] == 1
    assert white.counts[x] == 0
    assert black.counts[x] == 1
    assert white.acpl == round((0 + 40 + 120) / 3)
    assert white.mean_win_prob_loss == pytest.approx((0 + 12 + 22) / 3)
    assert white.accuracy == pytest.approx((move_accuracy(0) + move_accuracy(12) + move_accuracy(22)) / 3)
    assert [f"{k.move_number} {k.san}" for k in r.key_moments] == ["2... f6", "3. Bc4", "2. Nf3"]
    assert r.key_moments[0].classification == x
    assert r.summary[0].startswith(f"Білі: точність {round(white.accuracy)} %, 1 помилка, 1 неточність.")
    assert r.summary[1] == f"Чорні: точність {round(black.accuracy)} %, 1 груба помилка."
    assert r.language == "uk"
    en = game_report(_coached(None, expls))  # English by default
    assert en.language == "en"
    assert en.summary == [
        f"White: accuracy {round(white.accuracy)}%, 1 mistake, 1 inaccuracy.",
        f"Black: accuracy {round(black.accuracy)}%, 1 blunder.",
    ]
    assert en.model_dump(exclude={"summary", "language"}) == r.model_dump(exclude={"summary", "language"})
    tags = dict(report_tags(r))
    assert tags["WhiteAccuracy"] == f"{white.accuracy:.1f}"
    assert tags["BlackACPL"] == str(black.acpl)


def test_report_of_one_side_and_black_to_move_start() -> None:
    expls = [
        _expl("black", "Kd7", MoveClassification.BEST, 0.0, 0),
        _expl("black", "Kc6", MoveClassification.GOOD, 3, 9),
    ]
    coached = _coached("4k3/8/8/8/8/8/8/4K3 b - - 0 30", expls)
    game = coached.game.model_copy(update={"moves": (PgnMove(san="Kd7"), PgnMove(san="Kd2"), PgnMove(san="Kc6"))})
    coached = coached.model_copy(update={"game": game, "plies": (0, 2)})  # only Black was coached
    r = game_report(coached, language="uk")
    assert r.white is None
    assert r.black is not None
    assert r.summary == [f"Чорні: точність {round(r.black.accuracy)} %, без помилок."]
    assert [k.move_number for k in r.key_moments] == ["31...", "30..."]
    assert set(dict(report_tags(r))) == {"BlackAccuracy", "BlackACPL"}


async def test_report_of_a_coached_scholars_mate(engine: EngineClient) -> None:
    (game,) = parse_pgn(SCHOLAR)
    r = game_report(await coach_game(engine, game, depth=6, multipv=2))
    assert r.black is not None
    assert r.white is not None
    assert r.black.counts[MoveClassification.BLUNDER] == 1
    assert r.key_moments[0].san == "Nf6"
    assert r.key_moments[0].move_number == "3..."
    assert r.white.accuracy > r.black.accuracy
    assert "1 blunder" in r.summary[1]
