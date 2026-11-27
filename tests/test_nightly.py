"""Nightly tier (`-m nightly`, deselected by default): long explorations run by the scheduled CI workflow.

- the property suite with the nightly Hypothesis profile (2,000 new examples per property);
- the coaching analysis of every ply of the four test games: `delta_trace` decomposes exactly into the quiet-leaf
  traces for both colours, at a depth the per-push suite cannot afford.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from regence_sdk import EngineClient, parse_pgn

ROOT = Path(__file__).resolve().parent.parent
GAMES = ROOT / "tests" / "data" / "fastchess_games.pgn"

pytestmark = pytest.mark.nightly


def test_property_suite_with_the_nightly_profile() -> None:
    env = {**os.environ, "HYPOTHESIS_PROFILE": "nightly"}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(ROOT / "tests" / "test_properties.py")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=3600,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]


async def test_delta_trace_is_exact_on_every_ply_of_the_test_games(engine: EngineClient) -> None:
    games = parse_pgn(GAMES.read_text(encoding="utf-8"))
    assert len(games) == 4
    checked = 0
    for game in games:
        replay = await engine.replay([m.san for m in game.moves], fen=game.start_fen)
        played: list[str] = []
        for ply in replay.plies:
            r = await engine.analyze_move(ply.uci, fen=game.start_fen, moves=played, depth=10, multipv=3)
            best, leaf = r.best_leaf_trace, r.played_leaf_trace
            sigma = 1 if r.side_to_move == "white" else -1
            assert r.delta_trace.perspective == r.side_to_move
            assert r.delta_trace.total == sigma * (leaf.total - best.total)
            for name, delta in r.delta_trace.terms.items():
                assert delta == sigma * (leaf.terms[name].cp - best.terms[name].cp), (ply.fen, name)
            assert sum(r.delta_trace.terms.values()) == r.delta_trace.total
            assert r.is_best == (r.best.move == r.move)
            assert r.delta_cp >= 0
            assert not r.is_best or r.delta_cp == 0
            played.append(ply.uci)
            checked += 1
    assert checked > 250
