"""M10: tuning dataset from game PGNs (ARCHITECTURE §10.1, `tools/dataset.py`).

Quiet positions labelled with the game result, sampled per game with a fixed seed.
"""

from __future__ import annotations

import gzip
import json
import random
from pathlib import Path

import pytest

from regence_sdk import EngineClient, parse_pgn
from tools.dataset import (
    DatasetStats,
    build_dataset,
    fen_key,
    format_line,
    game_label,
    parse_line,
    sample_plies,
)

DATA = Path(__file__).parent / "data"
GAMES = DATA / "fastchess_games.pgn"


def test_labels_are_the_result_for_white() -> None:
    assert game_label("1-0") == 1.0
    assert game_label("0-1") == 0.0
    assert game_label("1/2-1/2") == 0.5
    assert game_label("*") is None


def test_fen_key_ignores_the_move_counters() -> None:
    assert fen_key("8/8/8/8/8/8/8/K6k w - - 12 40") == "8/8/8/8/8/8/8/K6k w - -"


def test_line_format_round_trips() -> None:
    line = format_line("8/8/8/8/8/8/8/K6k w - - 0 1", 0.5)
    assert line == "8/8/8/8/8/8/8/K6k w - - 0 1 | 0.5"
    assert parse_line(line) == ("8/8/8/8/8/8/8/K6k w - - 0 1", 0.5)
    for bad in ["no separator", "8/8/8/8/8/8/8/K6k w - - 0 1 | 0.7", "8/8 | x"]:
        with pytest.raises(ValueError, match="dataset line"):
            parse_line(bad)


def test_sampling_is_seeded_sorted_and_bounded() -> None:
    candidates = list(range(10, 60, 3))
    a = sample_plies(candidates, 5, random.Random(7))
    assert a == sample_plies(candidates, 5, random.Random(7))
    assert a != sample_plies(candidates, 5, random.Random(8))
    assert a == sorted(a)
    assert len(set(a)) == 5
    assert set(a) <= set(candidates)
    assert sample_plies(candidates[:3], 5, random.Random(7)) == candidates[:3]
    assert sample_plies([], 5, random.Random(7)) == []


async def test_build_keeps_quiet_labelled_positions(engine: EngineClient, tmp_path: Path) -> None:
    out = tmp_path / "positions.txt"
    stats = await build_dataset(engine, [GAMES], out, per_game=6, skip_plies=4, seed=3)
    lines = out.read_text(encoding="utf-8").splitlines()
    rows = [parse_line(line) for line in lines]
    games = parse_pgn(GAMES.read_text(encoding="utf-8"))

    assert stats.games == 4
    assert stats.positions == len(rows) > 0
    assert len(rows) <= 4 * 6
    assert len({fen_key(fen) for fen, _ in rows}) == len(rows)  # no duplicates
    assert json.loads((tmp_path / "positions.json").read_text(encoding="utf-8")) == stats.model_dump(mode="json")

    # Every kept position is a quiet ply (after the first skip_plies) of its game, labelled with that game's result.
    allowed: dict[str, float] = {}
    for game in games:
        replay = await engine.replay([m.san for m in game.moves], fen=game.start_fen, quiet=True)
        label = game_label(game.result)
        assert label is not None
        for ply in replay.plies[4:]:
            if ply.quiet:
                allowed[ply.fen] = label
    for fen, label in rows:
        assert allowed[fen] == label

    again = tmp_path / "again.txt"
    await build_dataset(engine, [GAMES], again, per_game=6, skip_plies=4, seed=3)
    assert again.read_text(encoding="utf-8") == out.read_text(encoding="utf-8")


async def test_build_skips_unfinished_and_broken_games(engine: EngineClient, tmp_path: Path) -> None:
    pgn = tmp_path / "mixed.pgn"
    pgn.write_text(
        '[Result "*"]\n\n1. e4 e5 2. Nf3 Nc6 *\n\n'
        '[Result "1-0"]\n\n1. e4 e5 2. Ke3 1-0\n\n'  # illegal move
        '[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1\n\n',
        encoding="utf-8",
    )
    stats = await build_dataset(engine, [pgn], tmp_path / "p.txt", per_game=10, skip_plies=0, seed=1)
    assert isinstance(stats, DatasetStats)
    assert (stats.games, stats.unfinished, stats.illegal) == (3, 1, 1)
    rows = [parse_line(x) for x in (tmp_path / "p.txt").read_text(encoding="utf-8").splitlines()]
    assert rows
    assert {label for _, label in rows} == {0.0}


async def test_build_skips_the_first_plies(engine: EngineClient, tmp_path: Path) -> None:
    pgn = tmp_path / "fools.pgn"
    pgn.write_text('[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1\n', encoding="utf-8")
    stats = await build_dataset(engine, [pgn], tmp_path / "p.txt", per_game=10, skip_plies=2, seed=1)
    assert (stats.candidates, stats.positions) == (1, 1)  # after 2. g4; the mate is not quiet
    ((fen, label),) = [parse_line(x) for x in (tmp_path / "p.txt").read_text(encoding="utf-8").splitlines()]
    assert fen.startswith("rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq")
    assert label == 0.0


async def test_build_reads_gzipped_pgn(engine: EngineClient, tmp_path: Path) -> None:
    plain = tmp_path / "games.pgn"
    plain.write_text(GAMES.read_text(encoding="utf-8"), encoding="utf-8")
    packed = tmp_path / "games.pgn.gz"
    packed.write_bytes(gzip.compress(GAMES.read_bytes()))
    # per_game above any game length: every quiet ply is kept, so the seed (which names the file) does not matter
    a = await build_dataset(engine, [plain], tmp_path / "a.txt", per_game=1000, skip_plies=4, seed=9)
    b = await build_dataset(engine, [packed], tmp_path / "b.txt", per_game=1000, skip_plies=4, seed=9)
    assert a.positions == b.positions > 0
    assert sorted((tmp_path / "a.txt").read_text(encoding="utf-8").splitlines()) == sorted(
        (tmp_path / "b.txt").read_text(encoding="utf-8").splitlines()
    )
