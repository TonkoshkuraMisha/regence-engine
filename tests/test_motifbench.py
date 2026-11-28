"""Motif accuracy against Lichess puzzle themes (M16, ARCHITECTURE §11.4): `tools.motifbench`."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest

from regence_sdk.schemas import MOTIF_NAMES, Motif, MotifName, MotifsResult
from tools import motifbench
from tools.motifbench import (
    BASELINE,
    PROXY_THEMES,
    PUZZLES,
    THEMES,
    MotifBench,
    MotifPuzzle,
    MotifScore,
    read_set,
    run_engine,
    score,
    select,
    solver_motifs,
    table,
    write_set,
)

# Changed only on purpose, with `tools.motifbench build` (and a new baseline).
PUZZLES_SHA256 = "b3d8ea54b2ddfcd92b60d54e08e0cb323cb5925550db0c6f07d31c4096365321"


def _row(pid: str, rating: int = 1500, popularity: int = 90, plays: int = 500, themes: str = "fork") -> dict[str, str]:
    return {
        "PuzzleId": pid,
        "FEN": "r3k3/8/8/1N6/8/8/8/4K3 b - - 0 1",
        "Moves": "a8a7 b5c7 e8e7 c7a8",
        "Rating": str(rating),
        "Popularity": str(popularity),
        "NbPlays": str(plays),
        "Themes": themes,
    }


def test_every_motif_has_its_lichess_theme() -> None:
    assert sorted([*THEMES.values(), *PROXY_THEMES]) == sorted(MOTIF_NAMES)
    assert len(set(THEMES)) == len(THEMES)


def test_select_keeps_file_order_and_the_golden_set_filter() -> None:
    rows = [
        _row("a"),
        _row("b", rating=700),  # too easy
        _row("c", popularity=10),  # unpopular
        _row("d", plays=50),  # too few plays
        _row("e", themes="fork mate"),
        _row("f"),
    ]
    picked = select(rows, 2)
    assert [p.id for p in picked] == ["a", "e"]
    assert picked[1].themes == ["fork", "mate"]
    assert picked[0].moves == ["a8a7", "b5c7", "e8e7", "c7a8"]


def _motif(name: MotifName, ply: int) -> Motif:
    return Motif(motif=name, ply=ply, side="white", move="b5c7", san="Nc7+", squares=["c7"], pieces=["N"])


def test_only_the_solvers_plies_count() -> None:
    # Ply 0 is the opponent's move that allowed the tactic; the solver plays plies 1, 3, ...
    result = MotifsResult(
        fen="x", moves=[], quiet_moves=[], motifs=[_motif("hanging_piece", 0), _motif("fork", 1), _motif("mate", 3)]
    )
    assert solver_motifs(result) == {"fork", "mate"}


def test_recall_and_precision() -> None:
    puzzles = [
        MotifPuzzle(id=str(i), fen="x", moves=[], themes=themes, rating=1500)
        for i, themes in enumerate([["fork"], ["fork"], ["pin"], []])
    ]
    bench = score(puzzles, [{"fork"}, set(), {"fork", "pin"}, {"fork"}])
    fork = next(s for s in bench.scores if s.motif == "fork")
    assert (fork.tagged, fork.found, fork.both) == (2, 3, 1)
    assert fork.recall == 50.0
    assert fork.precision == pytest.approx(100 / 3)
    skewer = next(s for s in bench.scores if s.motif == "skewer")
    assert skewer.recall is None
    assert skewer.precision is None
    text = table(bench)
    assert "| `fork` | `fork` | 2 | 3 | 50.0 % | 33.3 % |" in text
    assert "| `skewer` | `skewer` | 0 | 0 | n/a | n/a |" in text


def test_the_set_file_round_trips(tmp_path: Path) -> None:
    original = read_set(PUZZLES)
    out = tmp_path / "set.json"
    write_set(out, original)
    assert out.read_bytes() == PUZZLES.read_bytes()


def test_the_committed_set_is_pinned() -> None:
    assert hashlib.sha256(PUZZLES.read_bytes()).hexdigest() == PUZZLES_SHA256
    puzzle_set = read_set(PUZZLES)
    assert len(puzzle_set.puzzles) == motifbench.DEFAULT_COUNT
    assert len({p.id for p in puzzle_set.puzzles}) == len(puzzle_set.puzzles)


def test_detector_matches_the_committed_baseline(engine_path: Path) -> None:
    """The detector's accuracy on the committed set is exactly the committed one.

    A change of a §6.7 rule changes these numbers: re-run `uv run python -m tools.motifbench run --write-baseline
    tests/data/motifbench_baseline.json`, commit the baseline and record the table in TODO.md (M16).
    """
    puzzles = read_set(PUZZLES).puzzles
    bench = score(puzzles, [solver_motifs(r) for r in run_engine(puzzles, engine_path)])
    baseline = MotifBench.model_validate_json(BASELINE.read_text(encoding="utf-8"))
    assert bench == baseline, table(bench)


def test_score_model_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError, match="extra"):
        MotifScore.model_validate({"motif": "fork", "theme": "fork", "tagged": 1, "found": 1, "both": 1, "x": 0})


def test_analyze_mode_finds_the_fork_the_mistake_allows(engine_path: Path) -> None:
    """`run --analyze-depth`: the engine finds the line itself; the coach names what it finds."""
    puzzle = MotifPuzzle(
        id="x", fen="r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1", moves=["h7h6", "b5c7"], themes=["fork"], rating=1500
    )
    raws = asyncio.run(motifbench.analyze_all([puzzle, puzzle], depth=6, jobs=2, engine=engine_path))
    assert len(raws) == 2
    assert raws[0].model_copy(update={"time_ms": 0}) == raws[1].model_copy(update={"time_ms": 0})  # after ucinewgame
    assert "fork" in motifbench.analysis_motifs(raws[0])
    assert motifbench.coach_motifs(raws[0]) == {"fork"}  # named as the ignored threat Nc7+ (a fork)
    bench = score([puzzle], [motifbench.coach_motifs(raws[0])])
    assert next(s for s in bench.scores if s.motif == "fork").recall == 100.0
