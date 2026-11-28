"""Sparring (ARCHITECTURE §7, M18): a bot of the player's level from a chosen start, then a review of the game."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from regence_sdk import EngineClient, EngineCommandError, parse_pgn
from regence_sdk.sparring import Sparring

ROOT = Path(__file__).parents[1]
SCHOLAR_OPENING = ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6"]  # 4.Qxf7# next
FORK = '[Event "exercise"]\n[SetUp "1"]\n[FEN "r3k3/7p/8/1N6/8/8/8/4K3 w - - 0 1"]\n\n*\n'


async def test_an_opening_then_mate_ends_the_game(engine: EngineClient) -> None:
    s = Sparring(engine, player_elo=1200, color="white", opening=SCHOLAR_OPENING, seed=1)
    await s.start()
    assert s.ply_count == 6  # white to move: the bot waits
    turn = await s.play("Qxf7#")
    assert (turn.player_san, turn.bot_san, turn.outcome) == ("Qxf7#", None, "checkmate")
    assert s.result == "1-0"
    game = s.pgn()
    tags = dict(game.tags)
    assert (tags["Event"], tags["White"], tags["Black"], tags["WhiteElo"], tags["Result"]) == (
        "Regence sparring",
        "Player",
        "Regence 1200",
        "1200",
        "1-0",
    )
    assert "FEN" not in tags
    assert [m.san for m in game.moves] == [*SCHOLAR_OPENING, "Qxf7#"]
    with pytest.raises(EngineCommandError):
        await s.play("e1e2")  # the game is over


async def test_the_bot_opens_when_the_player_has_black_and_answers_every_move(engine: EngineClient) -> None:
    s = Sparring(engine, player_elo=1500, color="black", seed=7)
    await s.start()
    assert s.ply_count == 1
    turn = await s.play("e7e6")
    assert turn.player_san == "e6"
    assert turn.bot_san is not None
    assert turn.outcome is None
    assert s.ply_count == 3
    assert s.result == "*"
    assert dict(s.pgn().tags)["BlackElo"] == "1500"


async def test_an_illegal_move_changes_nothing(engine: EngineClient) -> None:
    s = Sparring(engine, player_elo=1500, seed=1)
    await s.start()
    with pytest.raises(EngineCommandError):
        await s.play("e2e5")
    assert s.ply_count == 0
    assert (await s.play("e4")).player_san == "e4"


async def test_the_same_seed_gives_the_same_bot(engine: EngineClient) -> None:
    replies = []
    for _ in range(2):
        await engine.new_game()
        s = Sparring(engine, player_elo=1500, seed=42)
        await s.start()
        replies.append([(await s.play(m)).bot_san for m in ("d4", "c4")])
    assert replies[0] == replies[1]


async def test_resign_and_a_bad_opening(engine: EngineClient) -> None:
    s = Sparring(engine, player_elo=1500, seed=1)
    await s.start()
    s.resign()
    assert s.result == "0-1"
    with pytest.raises(EngineCommandError):
        await Sparring(engine, player_elo=1500, opening=["e4", "e4"]).start()


async def test_from_an_exercise_the_player_is_the_side_to_move(engine: EngineClient) -> None:
    (exercise,) = parse_pgn(FORK)
    s = Sparring.from_exercise(engine, exercise, player_elo=1500, seed=3)
    assert s.color == "white"
    await s.start()
    turn = await s.play("Nc7+")
    assert turn.bot_san is not None  # the king steps away
    assert dict(s.pgn().tags)["FEN"] == "r3k3/7p/8/1N6/8/8/8/4K3 w - - 0 1"


async def test_the_review_covers_the_players_moves_after_the_opening(engine: EngineClient) -> None:
    s = Sparring(engine, player_elo=1000, color="white", opening=["e4", "e5"], seed=5)
    await s.start()
    for move in ("Nf3", "Bc4"):
        if s.result == "*":
            await s.play(move)
    coached = await s.review(depth=4)
    assert len(coached.explanations) == 2  # Nf3 and Bc4, not the opening's e4
    assert [coached.game.moves[i].san for i in coached.plies] == ["Nf3", "Bc4"]
    assert all(len(e.insights) <= 1 for e in coached.explanations)  # spoken to a beginner (§7 levels)


def _spar(*args: str, stdin: str, engine_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "regence_sdk.cli", "spar", *args, "--engine", str(engine_path)],
        cwd=ROOT,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )


def test_command_line_game_review_and_pgn(engine_path: Path, tmp_path: Path) -> None:
    out = tmp_path / "game.pgn"
    opening = " ".join(SCHOLAR_OPENING)
    proc = _spar("--elo", "1200", "--opening", opening, "--depth", "4", "-o", str(out), stdin="Qxf7#\n",
                 engine_path=engine_path)  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    assert "1-0" in proc.stderr
    (game,) = parse_pgn(out.read_text(encoding="utf-8"))
    assert dict(game.tags)["Result"] == "1-0"
    assert game.moves[-1].san == "Qxf7#"
    assert game.moves[-1].comments  # the review's comment on the player's move
    # Resigning at once, PGN on stdout.
    resigned = _spar("--elo", "1500", "--color", "black", "--seed", "1", stdin="resign\n", engine_path=engine_path)
    assert resigned.returncode == 0, resigned.stderr
    (short,) = parse_pgn(resigned.stdout)
    assert dict(short.tags)["Result"] == "1-0"
    assert len(short.moves) == 1  # the bot's first move
    # An illegal opening is a bad start.
    bad = _spar("--elo", "1500", "--opening", "e4 e4", stdin="", engine_path=engine_path)
    assert bad.returncode == 5
