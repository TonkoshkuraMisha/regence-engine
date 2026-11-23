"""C++ self-tests of the core used as a library (`regence_selftest`, built next to the engine from tests/cpp/)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from regence_sdk.engine_client import NO_WINDOW_FLAGS


def test_evaluator_parameters_belong_to_an_instance(engine_path: Path) -> None:
    """Two evaluators and two searchers with different parameters coexist, also searching concurrently."""
    binary = engine_path.parent / ("regence_selftest.exe" if sys.platform == "win32" else "regence_selftest")
    assert binary.is_file(), f"{binary} missing: build all targets (cmake --build build)"
    proc = subprocess.run(
        [str(binary)], capture_output=True, text=True, timeout=120, check=False, creationflags=NO_WINDOW_FLAGS
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().startswith("selftest ok"), proc.stdout
