"""Repository hygiene: the pre-commit set-up, dependency updates and the contributor documents exist and agree."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_pre_commit_hooks_are_pinned_to_exact_tags() -> None:
    config = _text(".pre-commit-config.yaml")
    revs = re.findall(r"^\s+rev: (\S+)$", config, flags=re.MULTILINE)
    assert len(revs) >= 2  # pre-commit-hooks and clang-format; ruff is pinned by uv.lock (next test)
    assert all(re.fullmatch(r"v\d+\.\d+\.\d+", rev) for rev in revs), revs


def test_pre_commit_ruff_is_the_ruff_of_the_lock_file() -> None:
    """The ruff hooks run the locked ruff, so a Dependabot bump of uv.lock cannot leave pre-commit behind."""
    lock = tomllib.loads(_text("uv.lock"))
    assert any(p["name"] == "ruff" for p in lock["package"])
    config = _text(".pre-commit-config.yaml")
    assert "ruff-pre-commit" not in config  # a second, separately pinned ruff
    for hook, entry in (("ruff-check", "ruff check --fix"), ("ruff-format", "ruff format")):
        block = re.search(rf"- id: {hook}\n((?:\s{{8,}}.*\n)+)", config)
        assert block, hook
        assert re.search(rf"entry: uv run --frozen {entry}\n", block.group(1)), block.group(1)
        assert "language: system" in block.group(1)


def test_pre_commit_runs_the_checks_the_constitution_asks_for() -> None:
    config = _text(".pre-commit-config.yaml")
    for hook in ("ruff-check", "ruff-format", "clang-format", "end-of-file-fixer", "mixed-line-ending"):
        assert f"id: {hook}" in config
    assert "fuzz/corpus/" in config  # corpus inputs are byte-exact regression cases, never reformatted


def test_clang_format_matches_the_editorconfig() -> None:
    style = _text(".clang-format")
    assert "IndentWidth: 4" in style
    assert "ColumnLimit: 120" in style
    editorconfig = _text(".editorconfig")
    assert "max_line_length = 120" in editorconfig


def test_ci_runs_pre_commit_and_the_release_waits_for_it() -> None:
    workflow = _text(".github/workflows/ci.yml")
    assert "uv run pre-commit run --all-files" in workflow
    assert re.search(r"needs: \[[^\]]*pre-commit[^\]]*\]", workflow)


def test_dependabot_covers_actions_and_python() -> None:
    config = _text(".github/dependabot.yml")
    for ecosystem in ("github-actions", "uv"):
        assert f"package-ecosystem: {ecosystem}" in config


@pytest.mark.parametrize("name", ["CONTRIBUTING.md", "SECURITY.md"])
def test_contributor_documents_exist_and_link_to_the_rules(name: str) -> None:
    text = _text(name)
    assert len(text.splitlines()) > 10
    assert ("CLAUDE.md" in text) if name == "CONTRIBUTING.md" else ("fuzz/corpus" in text)


def test_contributing_commands_are_the_ones_of_the_constitution() -> None:
    contributing = _text("CONTRIBUTING.md")
    claude = _text("CLAUDE.md")
    for command in ("uv run mypy regence_sdk tests tools", "uv run pytest -v", "cmake --build build"):
        assert command in contributing
        assert command in claude


def test_protocol_and_analysis_units_stay_below_500_lines() -> None:
    # M14 split uci_ext.cpp so that every unit stays reviewable; a unit that grows past the limit is split again.
    units = [*sorted((ROOT / "core" / "src").glob("uci_*.cpp")), ROOT / "core" / "src" / "analysis.cpp"]
    assert len(units) >= 7
    for unit in units:
        lines = unit.read_text(encoding="utf-8").count("\n")
        assert lines < 500, f"{unit.name} has {lines} lines"
