"""C++ unit tests of the core (`regence_unit`, doctest; sources in tests/cpp/unit_*.cpp)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from regence_sdk.engine_client import NO_WINDOW_FLAGS


def test_cpp_unit_tests_pass(engine_path: Path) -> None:
    """JSON writer, input parsing, SEE, evaluation symmetry, TT replacement, perft, book, sampler and analyses."""
    binary = engine_path.parent / ("regence_unit.exe" if sys.platform == "win32" else "regence_unit")
    assert binary.is_file(), f"{binary} missing: configure with REGENCE_UNIT_TESTS=ON (default) and build all targets"
    proc = subprocess.run(
        [str(binary)], capture_output=True, text=True, timeout=300, check=False, creationflags=NO_WINDOW_FLAGS
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = re.search(r"test cases:\s*(\d+)\s*\|\s*(\d+) passed\s*\|\s*(\d+) failed", proc.stdout)
    assert summary, proc.stdout
    total, passed, failed = (int(g) for g in summary.groups())
    assert failed == 0
    assert passed == total >= 38
