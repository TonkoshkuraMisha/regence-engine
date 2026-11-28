"""Training set from the player's mistakes (ARCHITECTURE §7, M18): exercises, merge, spaced repetition, commands."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from regence_sdk import EngineClient, MoveClassification
from regence_sdk.cli import main as cli_main
from regence_sdk.pgn import CoachedGame, PgnGame, coach_game, parse_pgn, write_pgn
from regence_sdk.training import INTERVALS, due, exercises, merge, review

GAMES = Path(__file__).parent / "data" / "fastchess_games.pgn"
TODAY = datetime.date(2026, 11, 28)


@pytest.fixture(scope="module")
def coached(engine_path: Path) -> list[CoachedGame]:
    import asyncio

    async def run() -> list[CoachedGame]:
        async with EngineClient(engine_path, hash_mb=16, book=False) as client:
            return [await coach_game(client, g, depth=4) for g in parse_pgn(GAMES.read_text(encoding="utf-8"))]

    return asyncio.run(run())


def _game_with(coached: CoachedGame, classes: list[MoveClassification]) -> CoachedGame:
    expls = tuple(coached.explanations[i].model_copy(update={"classification": c}) for i, c in enumerate(classes))
    return CoachedGame(game=coached.game, plies=coached.plies[: len(classes)], explanations=expls)


def test_one_exercise_per_mistake_or_blunder(coached: list[CoachedGame]) -> None:
    game = _game_with(
        coached[0],
        [
            MoveClassification.BLUNDER,
            MoveClassification.INACCURACY,
            MoveClassification.MISTAKE,
            MoveClassification.GOOD,
        ],
    )
    ex = exercises([game], today=TODAY)
    assert len(ex) == 2  # the inaccuracy and the good move are not exercises
    first, e = ex[0], game.explanations[0]
    assert first.tag("Event") == "Regence training"
    assert first.tag("FEN") == e.fen
    assert first.tag("Mistake") == e.played_san
    assert first.tag("Solution") == e.best_san
    assert (first.tag("Due"), first.tag("Interval"), first.tag("Reps")) == ("2026.11.28", "0", "0")
    assert [m.san for m in first.moves] == e.best_line_san
    assert first.tag("PlyCount") == str(len(e.best_line_san))
    assert first.comment == " ".join(e.summary.split())
    assert first.result == "*"
    # The file format is plain PGN: it reads back unchanged.
    assert parse_pgn(write_pgn(first)) == [first]


def test_only_the_players_moves(coached: list[CoachedGame]) -> None:
    game = _game_with(coached[0], [MoveClassification.BLUNDER] * 4)  # both sides' moves
    white = game.game.tag("White")
    assert white is not None
    mine = exercises([game], white, today=TODAY)
    assert mine
    assert all((x.tag("FEN") or "").split()[1] == "w" for x in mine)
    assert exercises([game], "nobody", today=TODAY) == []


def _exercise(fen: str, due_day: str, interval: str = "0") -> PgnGame:
    return PgnGame(tags=(("FEN", fen), ("Due", due_day), ("Interval", interval), ("Reps", "0")), result="*")


def test_merge_keeps_the_schedule_and_orders_by_due_date() -> None:
    old = [_exercise("a", "2026.12.05", "7"), _exercise("b", "2026.11.29", "1")]
    new = [_exercise("a", "2026.11.28"), _exercise("c", "2026.11.28")]
    merged = merge(old, new)
    assert [(g.tag("FEN"), g.tag("Due")) for g in merged] == [
        ("c", "2026.11.28"),
        ("b", "2026.11.29"),
        ("a", "2026.12.05"),  # kept its own schedule, not the new one
    ]
    assert [g.tag("FEN") for g in due(merged, datetime.date(2026, 11, 29))] == ["c", "b"]


def test_review_walks_the_intervals() -> None:
    x = _exercise("a", "2026.11.28")
    seen = []
    for _ in range(len(INTERVALS) + 1):
        x = review(x, True, TODAY)
        seen.append(int(x.tag("Interval") or "0"))
    assert seen == [*INTERVALS, INTERVALS[-1]]  # stays in the last box
    assert x.tag("Reps") == str(len(INTERVALS) + 1)
    assert x.tag("Due") == "2027.03.28"  # 120 days after today
    wrong = review(x, False, TODAY)
    assert (wrong.tag("Interval"), wrong.tag("Due")) == ("1", "2026.11.29")


def test_train_and_review_commands(engine_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "training.pgn"
    # "dev" has a mistake at depths 6 and 8 whatever the table history; "base" only a borderline one that every game
    # starting from an empty table (--jobs) no longer calls a mistake.
    args = ["train", str(GAMES), "--player", "dev", "--depth", "6", "-o", str(out), "--engine", str(engine_path)]
    assert cli_main(args) == 0
    first = parse_pgn(out.read_text(encoding="utf-8"))
    assert first
    assert all(g.tag("Event") == "Regence training" for g in first)
    assert cli_main(args) == 0  # the same games again: nothing new
    assert parse_pgn(out.read_text(encoding="utf-8")) == first
    capsys.readouterr()
    assert cli_main(["review", str(out), "--list"]) == 0
    listing = capsys.readouterr().out.splitlines()
    assert listing[0].startswith("1. ")
    assert cli_main(["review", str(out), "1", "right"]) == 0
    assert capsys.readouterr().out.startswith("next ")
    after = parse_pgn(out.read_text(encoding="utf-8"))
    assert sum(g.tag("Reps") == "1" for g in after) == 1
    assert cli_main(["review", str(out), "99", "right"]) == 1
    assert cli_main(["train", str(GAMES), "--player", "carol", "-o", str(out)]) == 3
