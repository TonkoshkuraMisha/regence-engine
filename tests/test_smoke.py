"""Milestone 0 smoke tests: the toolchain produced a working binary and the SDK imports."""

from __future__ import annotations

import re
import subprocess
import tomllib
from importlib.metadata import version
from pathlib import Path

import regence_sdk
from regence_sdk import EngineClient


def test_sdk_imports_and_version() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", regence_sdk.__version__)
    assert len(regence_sdk.TERM_NAMES) == 8


def test_versions_are_consistent() -> None:
    """One version everywhere: pyproject.toml, installed metadata, regence_sdk.__version__, engine id."""
    root = Path(__file__).resolve().parent.parent
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    header = (root / "core" / "include" / "uci_ext.hpp").read_text(encoding="utf-8")
    engine = re.search(r'ENGINE_NAME = "Regence ([^"]+)"', header)
    assert engine is not None
    assert regence_sdk.__version__ == project
    assert version("regence-engine") == project
    assert engine.group(1) == project


def test_binary_exists_in_unified_output_dir(engine_path: Path) -> None:
    assert engine_path.is_file()
    assert engine_path.parent.name == "bin"
    assert engine_path.parent.parent.name == "build"


def test_binary_answers_uci_over_raw_pipes(engine_path: Path) -> None:
    proc = subprocess.run(
        [str(engine_path)],
        input="uci\nisready\nquit\n",
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0].startswith("id name Regence")
    assert "uciok" in lines
    assert lines[-1] == "readyok"


async def test_async_client_handshake(engine: EngineClient) -> None:
    assert engine.running
    assert engine.name is not None
    assert engine.name.startswith("Regence")
    assert "Hash" in engine.options
    await engine.is_ready()
