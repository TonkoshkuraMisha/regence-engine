"""Build any git ref of Regence with the release flags and check its bench (ARCHITECTURE §9.2).

uv run python -m tools.build <ref> [--expect-bench N]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tools.fetch import CACHE, EXE, REPO_ROOT

_BENCH_LINE = re.compile(r"^\s*bench:\s*([\d,]+)\s*$", re.IGNORECASE | re.MULTILINE)
BENCH_TIMEOUT_S = 300


class BenchGuardError(RuntimeError):
    """The build has no expected bench, or its bench differs from the expected one."""


@dataclass(frozen=True)
class BuiltEngine:
    ref: str
    sha: str
    path: Path
    bench: int


def expected_bench(message: str) -> int | None:
    """The last `Bench: <n>` line of a commit message (commas allowed), or None."""
    matches = _BENCH_LINE.findall(message)
    return int(matches[-1].replace(",", "")) if matches else None


def _git(*args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _run(cmd: list[str], cwd: Path) -> None:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout}\n{proc.stderr}")


def run_bench(binary: Path) -> int:
    """Node count of `bench` (depth 10). The input ends at EOF: `quit` would interrupt the bench."""
    proc = subprocess.run(
        [str(binary)], input="bench\n", capture_output=True, text=True, timeout=BENCH_TIMEOUT_S, check=False
    )
    for line in proc.stdout.splitlines():
        if line.startswith("bench "):
            nodes = json.loads(line[len("bench ") :])["nodes"]
            if not isinstance(nodes, int):
                raise RuntimeError(f"bench nodes is not an integer: {line}")
            return nodes
    raise RuntimeError(f"{binary} printed no bench line:\n{proc.stdout}")


def build_ref(ref: str, expect: int | None = None) -> BuiltEngine:
    sha = _git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    expected = expect if expect is not None else expected_bench(_git("log", "-1", "--format=%B", sha))
    if expected is None:
        raise BenchGuardError(
            f"{ref} ({sha[:12]}) has no 'Bench: <n>' line in its commit message; pass --expect-bench to confirm one"
        )

    dest = CACHE / "engines" / f"regence-{sha[:12]}{EXE}"
    if not dest.exists():
        tree = CACHE / "worktrees" / sha
        if not (tree / ".git").exists():
            tree.parent.mkdir(parents=True, exist_ok=True)
            _git("worktree", "add", "--detach", str(tree), sha)
        build_dir = tree / "build"
        _run(
            [
                "cmake",
                "-S",
                str(tree),
                "-B",
                str(build_dir),
                "-G",
                "Ninja",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DCMAKE_CXX_COMPILER=g++",
                "-DREGENCE_PORTABLE=ON",
            ],
            cwd=tree,
        )
        _run(["cmake", "--build", str(build_dir)], cwd=tree)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build_dir / "bin" / f"regence_engine{EXE}", dest)

    bench = run_bench(dest)
    if bench != expected:
        raise BenchGuardError(f"{ref} ({sha[:12]}): bench {bench} differs from the expected {expected}")
    return BuiltEngine(ref=ref, sha=sha, path=dest, bench=bench)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ref")
    parser.add_argument("--expect-bench", type=int)
    args = parser.parse_args(argv)
    try:
        built = build_ref(args.ref, args.expect_bench)
    except BenchGuardError as e:
        print(f"bench guard: {e}", file=sys.stderr)
        return 2
    print(f"{built.ref} {built.sha[:12]} bench {built.bench} -> {built.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
