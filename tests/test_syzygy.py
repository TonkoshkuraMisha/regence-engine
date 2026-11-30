"""Milestone 12: Syzygy endgame tablebases through Fathom (ARCHITECTURE.md §4, §6.1).

Tests that need table files read them from ``REGENCE_SYZYGY_PATH`` (directories separated by ``os.pathsep``)
and are skipped without it. Expected results come from the Lichess tablebase (tablebase.lichess.ovh), a prober
independent of Fathom, queried on 2026-11-22.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from regence_sdk import AnalyzeMoveResult, CoachInterpreter, EngineClient, MoveClassification
from regence_sdk.engine_client import NO_WINDOW_FLAGS
from tools.pins import SYZYGY_TEST_TABLES

SYZYGY_ENV = "REGENCE_SYZYGY_PATH"
# With the tables reached from them by captures, which DTZ probes need.
NEEDED_TABLES = ("KQvK", "KQvKN", "KRvKB", "KRvK", "KBvK", "KNvK")

# White wins by Qxd2 (KQvK, DTZ 1); every other move keeps KQvKN (Lichess: d1d2 loss -18 for Black).
KQ_KN = "8/8/8/4k3/8/8/3n4/K2Q4 w - - 0 1"
# KQvK, White wins (DTZ 17). Lichess per move: d1f1 d1f3 d1h5 a1a2 a1b2 → DTZ -16; d1d4 d1d5 d1d6 hang the queen.
KQ_K = "8/8/8/4k3/8/8/8/K2Q4 w - - 0 1"
KQ_K_DRAWS = {"d1d4", "d1d5", "d1d6"}
# The same position 82 plies after the last zeroing move: only the DTZ -16 moves still win under the 50-move
# rule (Lichess: "loss" for them, "blessed-loss" for the 15 DTZ -18 moves, "draw" for the queen hangs).
KQ_K_82 = "8/8/8/4k3/8/8/8/K2Q4 w - - 82 1"
KQ_K_82_WINS = {"d1f1", "d1f3", "d1h5", "a1a2", "a1b2"}
# KRvKB, a theoretical draw (Lichess: every move draws) that the evaluation scores as a rook for a bishop.
KR_KB = "8/8/4k3/2b5/8/8/8/4K2R w - - 0 1"

TB_WIN_CP = 8999  # a root tablebase win as shown in `score cp` (ARCHITECTURE.md §6.1)
SCRIPT_TIMEOUT_S = 120.0


def _dirs(raw: str) -> list[Path]:
    return [Path(p) for p in raw.split(os.pathsep) if p]


@pytest.fixture(scope="session")
def syzygy_path() -> str:
    raw = os.environ.get(SYZYGY_ENV, "")
    if not raw:
        pytest.skip(f"{SYZYGY_ENV} is not set (directories with Syzygy files)")
    for name in NEEDED_TABLES:
        for ext in (".rtbw", ".rtbz"):
            if not any((d / (name + ext)).is_file() for d in _dirs(raw)):
                pytest.skip(f"{name}{ext} not found in {SYZYGY_ENV}={raw}")
    return raw


async def _script(engine_path: Path, lines: list[str]) -> list[str]:
    """Runs a piped script to EOF (finite searches finish first) and returns every output line."""
    proc = await asyncio.create_subprocess_exec(
        str(engine_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=NO_WINDOW_FLAGS,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(("\n".join(lines) + "\n").encode()), SCRIPT_TIMEOUT_S)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return out.decode().splitlines()


def _search_lines(out: list[str]) -> list[str]:
    return [ln for ln in out if ln.startswith("info depth ") and " pv " in ln]


def _last_score(out: list[str]) -> tuple[str, int]:
    m = re.search(r" score (cp|mate) (-?\d+) ", _search_lines(out)[-1])
    assert m is not None
    return m.group(1), int(m.group(2))


def _bestmove(out: list[str]) -> str:
    return next(ln for ln in out if ln.startswith("bestmove ")).split()[1]


def _tbhits(out: list[str]) -> int:
    m = re.search(r" tbhits (\d+) ", _search_lines(out)[-1])
    return int(m.group(1)) if m else 0


def _largest(out: list[str]) -> list[int]:
    notes = [re.fullmatch(r"info string Syzygy tablebases: largest (\d+) pieces", ln) for ln in out]
    return [int(m.group(1)) for m in notes if m]


def _setpath(path: str) -> str:
    return f"setoption name SyzygyPath value {path}"


# --------------------------------------------------------------------------- options (no tables needed)


def test_ci_downloads_every_table_the_tests_need() -> None:
    pinned = {d.member for d in SYZYGY_TEST_TABLES}
    assert pinned == {name + ext for name in NEEDED_TABLES for ext in (".rtbw", ".rtbz")}


async def test_syzygy_options_are_declared(engine_path: Path) -> None:
    out = await _script(engine_path, ["uci"])
    assert "option name SyzygyPath type string default <empty>" in out
    assert "option name SyzygyProbeLimit type spin default 7 min 0 max 7" in out


async def test_a_directory_without_tables_loads_nothing(engine_path: Path, tmp_path: Path) -> None:
    out = await _script(engine_path, [_setpath(str(tmp_path)), "isready", f"position fen {KQ_K}", "go depth 4"])
    assert _largest(out) == [0]
    assert not any(ln.startswith("error ") for ln in out)
    assert _bestmove(out) != "0000"
    assert all(" tbhits " not in ln for ln in _search_lines(out))


async def test_invalid_probe_limit_is_an_error(engine_path: Path) -> None:
    out = await _script(engine_path, ["setoption name SyzygyProbeLimit value many", "isready"])
    assert any(ln.startswith('error {"command":"setoption"') for ln in out)


# --------------------------------------------------------------------------- with tables


async def test_tables_load_and_unload(engine_path: Path, syzygy_path: str) -> None:
    out = await _script(
        engine_path,
        [_setpath(syzygy_path), "isready", _setpath("<empty>"), "isready", f"position fen {KQ_KN}", "go depth 4"],
    )
    loaded, unloaded = _largest(out)
    assert loaded >= 3
    assert unloaded == 0
    assert _tbhits(out) == 0


async def test_wdl_probes_in_search_score_a_conversion_as_a_win(engine_path: Path, syzygy_path: str) -> None:
    """Root KQvKN (4 pieces) is above the probe limit; Qxd2 reaches KQvK, which the search probes."""
    client = EngineClient(engine_path, hash_mb=16, command_timeout=120.0)
    await client.start()
    try:
        plain = await client.go(KQ_KN, depth=5)
        await client.set_options({"SyzygyPath": syzygy_path, "SyzygyProbeLimit": 3})
        probed = await client.go(KQ_KN, depth=5)
    finally:
        await client.quit()
    assert plain.info[-1].score_cp is not None
    assert plain.info[-1].score_cp < 2000
    assert plain.info[-1].tbhits is None
    assert probed.move == "d1d2"
    assert probed.info[-1].score_cp == TB_WIN_CP
    assert probed.info[-1].tbhits is not None
    assert probed.info[-1].tbhits > 0


async def test_probe_limit_zero_disables_probing(engine_path: Path, syzygy_path: str) -> None:
    out = await _script(
        engine_path,
        [_setpath(syzygy_path), "setoption name SyzygyProbeLimit value 0", f"position fen {KQ_KN}", "go depth 5"],
    )
    kind, score = _last_score(out)
    assert kind == "cp"
    assert score < 2000
    assert _tbhits(out) == 0


@pytest.mark.parametrize("depth", [1, 4, 8])
async def test_root_win_reports_the_tablebase_score(engine_path: Path, syzygy_path: str, depth: int) -> None:
    out = await _script(engine_path, [_setpath(syzygy_path), f"position fen {KQ_K}", f"go depth {depth}"])
    assert _bestmove(out) not in KQ_K_DRAWS
    kind, score = _last_score(out)
    assert (kind, score) == ("cp", TB_WIN_CP) or (kind == "mate" and score > 0)


async def test_root_draw_reports_zero_where_the_evaluation_sees_a_rook_up(engine_path: Path, syzygy_path: str) -> None:
    plain = await _script(engine_path, [f"position fen {KR_KB}", "go depth 6"])
    probed = await _script(engine_path, [_setpath(syzygy_path), f"position fen {KR_KB}", "go depth 6"])
    assert _last_score(plain)[1] > 100
    assert _last_score(probed) == ("cp", 0)


@pytest.mark.parametrize("depth", [1, 4, 8])
async def test_dtz_keeps_the_win_under_the_50_move_rule(engine_path: Path, syzygy_path: str, depth: int) -> None:
    out = await _script(engine_path, [_setpath(syzygy_path), f"position fen {KQ_K_82}", f"go depth {depth}"])
    assert _bestmove(out) in KQ_K_82_WINS
    assert _last_score(out) == ("cp", TB_WIN_CP)


async def test_dtz_ranking_respects_searchmoves(engine_path: Path, syzygy_path: str) -> None:
    """Among d1b1 (a win spoiled by the 50-move rule) and d1d4 (hangs the queen), d1b1 ranks higher; both draw."""
    out = await _script(
        engine_path, [_setpath(syzygy_path), f"position fen {KQ_K_82}", "go depth 4 searchmoves d1d4 d1b1"]
    )
    assert _bestmove(out) == "d1b1"
    assert _last_score(out) == ("cp", 0)


def _bench_nodes(out: list[str]) -> int:
    m = re.search(r'"nodes":(\d+),', next(ln for ln in out if ln.startswith("bench ")))
    assert m is not None
    return int(m.group(1))


async def test_bench_does_not_depend_on_tablebases(engine_path: Path, syzygy_path: str) -> None:
    plain = await _script(engine_path, ["bench depth 8"])
    probed = await _script(engine_path, [_setpath(syzygy_path), "bench depth 8"])
    assert _bench_nodes(probed) == _bench_nodes(plain)


@pytest.fixture
async def tb_client(engine_path: Path, syzygy_path: str) -> AsyncIterator[EngineClient]:
    client = EngineClient(engine_path, hash_mb=16, command_timeout=120.0)
    await client.start()
    await client.set_option("SyzygyPath", syzygy_path)
    try:
        yield client
    finally:
        await client.quit()


async def test_analyze_move_without_tables_has_no_tablebase_verdict(engine: EngineClient) -> None:
    result = await engine.analyze_move("d1d4", KQ_K, depth=4)
    assert result.tablebase is None


async def test_analyze_move_ranks_the_root_like_go(tb_client: EngineClient) -> None:
    result = await tb_client.analyze_move("d1b1", KQ_K_82, depth=5, multipv=3)
    assert result.tablebase is not None
    assert (result.tablebase.pieces, result.tablebase.best, result.tablebase.played) == (3, "win", "cursed_win")
    assert result.best.move in KQ_K_82_WINS
    assert all(c.move in KQ_K_82_WINS for c in result.candidates)
    assert result.best.score_cp == TB_WIN_CP
    assert result.played.score_cp == 0
    assert not result.is_best


async def test_analyze_move_probes_below_a_root_outside_the_limit(tb_client: EngineClient) -> None:
    await tb_client.set_option("SyzygyProbeLimit", 3)
    result = await tb_client.analyze_move("a1b2", KQ_KN, depth=5)
    assert result.tablebase is None  # 4 pieces: the root is not ranked
    assert result.best.move == "d1d2"
    assert result.best.score_cp == TB_WIN_CP


@pytest.mark.parametrize(
    ("fen", "move", "lost", "fifty"),
    [
        (KQ_K, "d1d4", "виграш", False),  # hangs the queen: a dead draw
        (KQ_K_82, "d1b1", "виграш", True),  # still wins on the board, but not within the 50-move rule
    ],
)
async def test_coach_names_a_thrown_away_tablebase_win(
    tb_client: EngineClient, fen: str, move: str, lost: str, fifty: bool
) -> None:
    exp = await CoachInterpreter(language="uk").explain_move(tb_client, move, fen, depth=5)
    assert exp.classification == MoveClassification.BLUNDER
    assert exp.motif == "tactical"
    assert exp.insights[0].term == "tablebase"
    text = exp.insights[0].message
    assert "Syzygy" in text
    assert lost in text
    assert "нічи" in text
    assert ("50 ходів" in text) == fifty
    assert text in exp.summary


async def test_coach_on_a_move_that_keeps_the_tablebase_win(tb_client: EngineClient) -> None:
    exp = await CoachInterpreter(language="uk").explain_move(tb_client, "a1b1", KQ_K, depth=5)
    assert exp.classification == MoveClassification.BEST
    assert exp.insights == []
    assert "Syzygy" in exp.summary
    assert "виграна" in exp.summary


async def test_coach_on_a_tablebase_draw(tb_client: EngineClient) -> None:
    exp = await CoachInterpreter().explain_move(tb_client, "h1h5", KR_KB, depth=5)  # English
    assert exp.classification == MoveClassification.BEST
    assert "draw" in exp.summary
    assert "Syzygy" in exp.summary


def test_analyze_move_result_of_an_older_engine_has_no_tablebase_field() -> None:
    # Engines before protocol 1.3 send no "tablebase" member; the SDK still reads their replies.
    assert AnalyzeMoveResult.model_fields["tablebase"].default is None
