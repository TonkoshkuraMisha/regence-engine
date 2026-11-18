"""Milestone 0 smoke tests: the toolchain produced a working binary and the SDK imports."""

from __future__ import annotations

import subprocess
from pathlib import Path

import regence_sdk
from regence_sdk import EngineClient


def test_sdk_imports_and_version() -> None:
    assert regence_sdk.__version__ == "0.1.0"
    assert len(regence_sdk.TERM_NAMES) == 8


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
