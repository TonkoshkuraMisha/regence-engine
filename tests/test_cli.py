"""`regence-coach`: coach every game of a PGN file from the command line (ARCHITECTURE §7)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from regence_sdk import parse_pgn

ROOT = Path(__file__).parents[1]
SCHOLAR = '[Event "t"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n{old} 1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'
SHORT = '[Event "u"]\n[Result "*"]\n\n1. d4 d5 *\n'
TIMEOUT_S = 300


def _run(*args: str, engine_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "regence_sdk.cli", *args, "--engine", str(engine_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_S,
        check=False,
    )


def test_coaches_every_game_and_adds_the_report(engine_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "in.pgn"
    src.write_text(SCHOLAR + "\n" + SHORT, encoding="utf-8")
    out = tmp_path / "out.pgn"
    proc = _run(str(src), "-o", str(out), "--depth", "6", "--multipv", "2", engine_path=engine_path)
    assert proc.returncode == 0, proc.stderr
    scholar, short = parse_pgn(out.read_text(encoding="utf-8"))
    tags = dict(scholar.tags)
    assert tags["White"] == "A"
    assert float(tags["WhiteAccuracy"]) > float(tags["BlackAccuracy"])
    assert int(tags["BlackACPL"]) > 0
    assert scholar.comment is not None
    assert scholar.comment.startswith("White: accuracy")  # English by default
    assert scholar.comment.endswith("old")
    assert scholar.moves[5].san == "Nf6"
    assert 4 in scholar.moves[5].nags  # ?? for the blunder
    assert all(m.comments for m in scholar.moves)
    assert len(short.moves) == 2
    assert "WhiteAccuracy" in dict(short.tags)
    assert "2 games" in proc.stderr


def test_one_side_to_stdout(engine_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "in.pgn"
    src.write_text(SHORT, encoding="utf-8")
    proc = _run(str(src), "--depth", "4", "--side", "black", engine_path=engine_path)
    assert proc.returncode == 0, proc.stderr
    (game,) = parse_pgn(proc.stdout)
    assert "BlackAccuracy" in dict(game.tags)
    assert "WhiteAccuracy" not in dict(game.tags)
    assert game.moves[0].comments == ()
    assert len(game.moves[1].comments) == 1


def test_invalid_pgn_and_missing_engine(engine_path: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.pgn"
    bad.write_text('[Event "x"]\n\n1. e4 {open *\n', encoding="utf-8")
    proc = _run(str(bad), engine_path=engine_path)
    assert proc.returncode == 1
    assert "line 3" in proc.stderr
    good = tmp_path / "good.pgn"
    good.write_text(SHORT, encoding="utf-8")
    proc = _run(str(good), engine_path=tmp_path / "missing-engine.exe")
    assert proc.returncode == 2


def test_ukrainian_comments(engine_path: Path, tmp_path: Path) -> None:
    src = tmp_path / "in.pgn"
    src.write_text(SCHOLAR, encoding="utf-8")
    proc = _run(str(src), "--depth", "4", "--multipv", "2", "--lang", "uk", engine_path=engine_path)
    assert proc.returncode == 0, proc.stderr
    (game,) = parse_pgn(proc.stdout)
    assert game.comment is not None
    assert game.comment.startswith("Білі: точність")
    assert "Nf6 — груба помилка" in game.moves[5].comments[-1]
    assert all(any("\u0400" <= ch <= "\u04ff" for ch in c) for m in game.moves for c in m.comments)
    bad = _run(str(src), "--lang", "de", engine_path=engine_path)
    assert bad.returncode != 0


def test_the_coach_searches_at_depth_12_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    """TODOME 11 (a): depth 12 agrees with the depth-20 reference far more often than 10 (88.8 vs 77.9 %)."""
    import inspect

    from regence_sdk import CoachInterpreter, coach_game
    from regence_sdk.cli import main
    from regence_sdk.coach_interpreter import COACH_DEPTH

    assert COACH_DEPTH == 12
    assert inspect.signature(CoachInterpreter.explain_move).parameters["depth"].default == COACH_DEPTH
    assert inspect.signature(coach_game).parameters["depth"].default == COACH_DEPTH
    for sub in ([], ["profile"], ["train"]):
        with pytest.raises(SystemExit):
            main([*sub, "--help"])
        assert "(default: 12)" in capsys.readouterr().out


def test_jobs_do_not_change_the_output(engine_path: Path, tmp_path: Path) -> None:
    """Every game starts from an empty table on its engine, so the coached file is the same for any --jobs."""
    src = tmp_path / "in.pgn"
    src.write_text(SCHOLAR + "\n" + SHORT + "\n" + SCHOLAR.replace('"t"', '"t2"'), encoding="utf-8")
    outputs = []
    for jobs in ("1", "3"):
        proc = _run(str(src), "--depth", "6", "--multipv", "2", "--jobs", jobs, engine_path=engine_path)
        assert proc.returncode == 0, proc.stderr
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]
    assert [dict(g.tags)["Event"] for g in parse_pgn(outputs[0])] == ["t", "u", "t2"]  # file order
