"""tools.mutate: the mutant catalogue applies to the tree, mutants are applied and always restored, outcomes and
the report (M14 nightly mutation testing). The full run itself is the nightly CI job, not a pytest test."""

from __future__ import annotations

import importlib.util
import py_compile
import sys
from pathlib import Path

import pytest

from tools import mutate
from tools.mutate import UNIT, Applied, CatalogueError, Mutant, Outcome


def _mutant(
    file: str = "core/x.cpp", old: str = "a + b", new: str = "a - b", checks: tuple[str, ...] = (UNIT,)
) -> Mutant:
    return Mutant("m1", file, old, new, checks, "why")


def test_the_catalogue_applies_to_the_current_tree() -> None:
    mutate.check_catalogue(mutate.MUTANTS)
    assert len(mutate.MUTANTS) >= 16
    assert any(m.is_cpp for m in mutate.MUTANTS)
    assert any(not m.is_cpp for m in mutate.MUTANTS)


def test_catalogue_errors_are_named(tmp_path: Path) -> None:
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.cpp").write_text("a + b; a + b;", encoding="utf-8")
    bad = [
        _mutant(),  # occurs twice
        Mutant("m1", "core/missing.cpp", "x", "y", (UNIT,), "why"),  # duplicate id, missing file
        Mutant("m3", "core/x.cpp", "a + b; a + b;", "a + b; a + b;", ("tests/none.py",), "why"),
    ]
    with pytest.raises(CatalogueError) as e:
        mutate.check_catalogue(bad, tmp_path)
    text = str(e.value)
    assert "occurs 2 times" in text
    assert "duplicate id" in text
    assert "does not exist" in text
    assert "does not change the text" in text
    assert "check tests/none.py does not exist" in text


def test_applied_restores_the_exact_bytes_also_on_error(tmp_path: Path) -> None:
    path = tmp_path / "core" / "x.cpp"
    path.parent.mkdir()
    original = b"int f() { return a + b; }\r\n// crlf kept\n"
    path.write_bytes(original)
    m = _mutant()
    with Applied(m, tmp_path):
        assert "a - b" in path.read_text(encoding="utf-8")
    assert path.read_bytes() == original
    with pytest.raises(RuntimeError), Applied(m, tmp_path):
        raise RuntimeError("check crashed")
    assert path.read_bytes() == original


def test_applied_drops_the_bytecode_of_a_python_mutant(tmp_path: Path) -> None:
    # A same-length mutant restored within one second keeps size and mtime (in whole seconds): CPython would run
    # the bytecode compiled from the mutant after the restore (found while adding the coach mutants).
    path = tmp_path / "regence_sdk" / "x.py"
    path.parent.mkdir()
    path.write_text("def f(a, b):\n    return a == b\n", encoding="utf-8")
    cached = Path(importlib.util.cache_from_source(str(path)))
    m = Mutant("eq", "regence_sdk/x.py", "a == b", "a != b", ("tests/test_x.py",), "equality flipped")
    py_compile.compile(str(path), cfile=str(cached))  # bytecode of the original
    with Applied(m, tmp_path):
        assert not cached.exists()
        py_compile.compile(str(path), cfile=str(cached))  # what the mutant's check run leaves behind
    assert not cached.exists()
    assert path.read_text(encoding="utf-8").endswith("a == b\n")


def test_check_commands_build_cpp_mutants_and_run_their_checks(tmp_path: Path) -> None:
    cpp = mutate.check_commands(_mutant(checks=(UNIT, "tests/test_pgn.py")), tmp_path)
    assert cpp[0] == ["cmake", "--build", str(tmp_path)]
    assert Path(cpp[1][0]).name.startswith("regence_unit")
    assert cpp[2][-1] == "tests/test_pgn.py"
    py = mutate.check_commands(_mutant(file="regence_sdk/pgn.py", checks=("tests/test_pgn.py",)), tmp_path)
    assert len(py) == 1
    assert py[0][:3] == [sys.executable, "-m", "pytest"]


def test_killed_and_survived(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "regence_sdk" / "x.py"
    path.parent.mkdir()
    path.write_text("VALUE = 1\n", encoding="utf-8")
    m = Mutant("m", "regence_sdk/x.py", "VALUE = 1", "VALUE = 2", ("tests/t.py",), "why")
    # The check reads the mutated file: it fails (kills) when VALUE is 2.
    failing = [sys.executable, "-c", f"import sys; sys.exit('VALUE = 2' in open({str(path)!r}).read())"]
    monkeypatch.setattr(mutate, "check_commands", lambda _m, _b: [failing])
    killed = mutate.run_mutant(m, tmp_path, 60.0, tmp_path)
    assert killed.killed
    assert path.read_text(encoding="utf-8") == "VALUE = 1\n"
    monkeypatch.setattr(mutate, "check_commands", lambda _m, _b: [[sys.executable, "-c", "pass"]])
    survived = mutate.run_mutant(m, tmp_path, 60.0, tmp_path)
    assert not survived.killed
    monkeypatch.setattr(mutate, "check_commands", lambda _m, _b: [[sys.executable, "-c", "import time; time.sleep(5)"]])
    timed_out = mutate.run_mutant(m, tmp_path, 1.0, tmp_path)
    assert timed_out.killed
    assert "timeout" in timed_out.detail


def test_report_lists_survivors() -> None:
    a = Mutant("a", "core/a.cpp", "x", "y", (UNIT,), "a is wrong")
    b = Mutant("b", "regence_sdk/b.py", "x", "y", ("tests/t.py",), "b is wrong")
    text = mutate.report([Outcome(a, True, 3.0, "regence_unit failed"), Outcome(b, False, 2.0, "every check passed")])
    assert text.startswith("# Mutation testing: 1 of 2 mutants killed")
    assert "| `b` | `regence_sdk/b.py` | **survived** |" in text
    assert "- `b`: b is wrong" in text
    assert "Survivors" not in mutate.report([Outcome(a, True, 3.0, "x")])


def test_select_and_cli_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert [m.id for m in mutate.select(mutate.MUTANTS, ["json-comma"])] == ["json-comma"]
    assert mutate.main(["run", "--only", "no-such-mutant"]) == 2
    assert "unknown mutant no-such-mutant" in capsys.readouterr().err
    assert mutate.main(["check"]) == 0
    assert mutate.main(["list"]) == 0
    assert "tt-replace-margin" in capsys.readouterr().out
