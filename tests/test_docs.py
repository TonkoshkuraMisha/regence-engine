"""docs/GUIDE.md stays in step with the code: everything a user can configure or run is mentioned there."""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "GUIDE.md").read_text(encoding="utf-8")


def _missing(names: list[str]) -> list[str]:
    return [n for n in names if f"`{n}`" not in GUIDE and f"| {n} |" not in GUIDE]


def test_guide_lists_every_uci_option(engine_path: Path) -> None:
    out = subprocess.run(
        [str(engine_path)], input="uci\nquit\n", capture_output=True, text=True, timeout=30, check=True
    )
    names = re.findall(r"^option name (.+?) type ", out.stdout, flags=re.MULTILINE)
    assert len(names) >= 20
    assert _missing(names) == []


def test_guide_lists_every_match_subcommand() -> None:
    out = subprocess.run(
        [sys.executable, "-m", "tools.match", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    found = re.search(r"\{([a-z,]+)\}", out.stdout)
    assert found is not None
    for sub in found.group(1).split(","):
        assert f"tools.match {sub}" in GUIDE, sub


def test_guide_lists_every_pytest_marker_and_test_file() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    markers = [m.split(":")[0] for m in config["tool"]["pytest"]["ini_options"]["markers"]]
    assert _missing(markers) == []
    assert _missing([p.name for p in sorted((ROOT / "tests").glob("test_*.py"))]) == []


def test_guide_lists_every_cmake_option() -> None:
    cmake = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
    names = re.findall(r"option\((REGENCE_\w+)", cmake) + re.findall(r"set\((REGENCE_\w+) \"[^\"]*\" CACHE", cmake)
    assert "REGENCE_PORTABLE" in names
    assert _missing(names) == []


def test_guide_lists_every_ci_job() -> None:
    """Every job of every workflow (ci.yml on push, nightly.yml on a schedule) is described in the guide."""
    jobs: list[str] = []
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        jobs += re.findall(r"^    name: (.+)$", workflow.read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert len(jobs) >= 9
    assert [j for j in jobs if j not in GUIDE] == []


@pytest.mark.parametrize("path", ["ARCHITECTURE.md", "TODO.md", "CLAUDE.md", ".github/workflows/ci.yml", "fuzz/corpus"])
def test_guide_links_point_to_existing_files(path: str) -> None:
    assert path in GUIDE or path.split("/")[-1] in GUIDE
    assert (ROOT / path).exists()
