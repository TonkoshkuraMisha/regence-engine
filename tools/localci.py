"""Local CI: the gates of `.github/workflows/ci.yml` that run on this machine, in one command, with no Actions minutes.

    uv run python -m tools.localci              # every local step (about 10 minutes)
    uv run python -m tools.localci --quick      # build, smoke check, lint, types, pytest (about 3 minutes)
    uv run python -m tools.localci --list       # the steps and the CI jobs they stand in for
    uv run python -m tools.localci --only clang-tidy fuzz
    uv run python -m tools.localci --skip coachbench

Every step runs even when an earlier one failed, except that nothing runs after a failed build. The output of each
step goes to `.cache/localci/<step>.log`; the summary lists the result and time of every step, the end of the log of
each failed one, and the parts of CI that cannot run here (the Linux runtime check, the sanitizers, libFuzzer, the
release). The engine is built as in CLAUDE.md §2 (native, not `REGENCE_PORTABLE`; search results are the same).
When `g++`, `cmake` or `ninja` is not on PATH, the WinGet locations of CLAUDE.md §1 are added for the steps.
Exit code: 0 every step passed, 1 a step failed, 2 a bad option.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tools.build import expected_bench

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / ".cache" / "localci"
STEP_TIMEOUT_S = 1800.0
TAIL_LINES = 25
PERFT5_NODES = 4865609
EXE = ".exe" if sys.platform == "win32" else ""
ENGINE = ROOT / "build" / "bin" / f"regence_engine{EXE}"

# The CI jobs (ids in ci.yml) that do not run here, and what of the others is missing.
NOT_HERE: dict[str, str] = {
    "sanitizers": "ASan + UBSan need Linux (GCC on MinGW has no sanitizer runtime)",
    "release": "runs only for a tag `v*` on GitHub",
}
PARTLY: dict[str, str] = {
    "linux-gcc": "the manylinux build, its glibc <= 2.28 check and the Linux wheel need Linux",
    "fuzz": "here the standalone driver replays and mutates the corpus without libFuzzer and ASan/UBSan",
}


@dataclass(frozen=True)
class Outcome:
    ok: bool
    log: str = ""


@dataclass(frozen=True)
class Step:
    name: str
    jobs: tuple[str, ...]  # the CI jobs (ids in ci.yml) this step stands in for
    what: str
    run: Callable[[Mapping[str, str]], Outcome]
    quick: bool = False
    build: bool = False  # nothing runs after this step fails


def command(*args: str | Path, cwd: Path = ROOT) -> Callable[[Mapping[str, str]], Outcome]:
    """A step that runs one command; it passes when the command exits with 0."""
    return commands([str(a) for a in args], cwd=cwd)


def commands(*cmds: Sequence[str | Path], cwd: Path = ROOT) -> Callable[[Mapping[str, str]], Outcome]:
    """A step that runs commands in order and stops at the first that exits with another code than 0."""

    def run(env: Mapping[str, str]) -> Outcome:
        log: list[str] = []
        for cmd in cmds:
            argv = [str(a) for a in cmd]
            log.append("$ " + " ".join(argv))
            try:
                proc = subprocess.run(
                    argv,
                    cwd=cwd,
                    env=dict(env),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=STEP_TIMEOUT_S,
                    check=False,
                )
            except FileNotFoundError:
                return Outcome(False, "\n".join([*log, f"command not found: {argv[0]}"]))
            except subprocess.TimeoutExpired:
                return Outcome(False, "\n".join([*log, f"timed out after {STEP_TIMEOUT_S:.0f} s"]))
            log += [proc.stdout.rstrip(), proc.stderr.rstrip()]
            if proc.returncode != 0:
                return Outcome(False, "\n".join([*log, f"exit code {proc.returncode}"]))
        return Outcome(True, "\n".join(log))

    return run


def unexpected_dlls(objdump: str) -> list[str]:
    """The DLLs of `objdump -p` output other than KERNEL32 and the UCRT API sets (the static-linking rule)."""
    names = re.findall(r"DLL Name: (\S+)", objdump)
    allowed = re.compile(r"(KERNEL32\.dll|api-ms-win-crt-[a-z0-9-]+\.dll)", re.IGNORECASE)
    return [n for n in names if not allowed.fullmatch(n)]


def smoke_problems(output: str, bench: int | None) -> list[str]:
    """What is wrong with the engine's answer to `uci`, `isready`, `perft 5` from the start and `bench`."""
    lines = output.splitlines()
    problems = [f"no {word}" for word in ("uciok", "readyok") if word not in lines]
    if f'"nodes":{PERFT5_NODES}' not in output:
        problems.append(f"perft 5 is not {PERFT5_NODES:,}")
    found = re.search(r'^bench \{.*?"nodes":(\d+)', output, flags=re.MULTILINE)
    if found is None:
        problems.append("no bench line")
    elif bench is not None and int(found.group(1)) != bench:
        problems.append(
            f"bench {int(found.group(1)):,} differs from the last recorded Bench: {bench:,} "
            "(a search or evaluation change needs a commit with a new Bench: line)"
        )
    return problems


def last_recorded_bench() -> int | None:
    """The `Bench:` line of the newest commit that has one."""
    proc = subprocess.run(
        ["git", "log", "-1", "--grep=^Bench:", "--format=%B"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return expected_bench(proc.stdout) if proc.returncode == 0 else None


def _static_link(env: Mapping[str, str]) -> Outcome:
    proc = subprocess.run(["objdump", "-p", str(ENGINE)], env=dict(env), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return Outcome(False, proc.stdout + proc.stderr)
    bad = unexpected_dlls(proc.stdout)
    listed = "\n".join(re.findall(r"DLL Name: \S+", proc.stdout))
    return Outcome(not bad, listed + ("\nunexpected dynamic dependency: " + ", ".join(bad) if bad else ""))


def _smoke(env: Mapping[str, str]) -> Outcome:
    proc = subprocess.run(
        [str(ENGINE)],
        input="uci\nisready\nposition startpos\nperft 5\nbench\n",
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=STEP_TIMEOUT_S,
        check=False,
    )
    problems = smoke_problems(proc.stdout, last_recorded_bench())
    shown = "\n".join(line for line in proc.stdout.splitlines() if line.startswith(("perft ", "bench ")))
    return Outcome(not problems, "\n".join([shown, *problems]))


def _clang_tidy(env: Mapping[str, str]) -> Outcome:
    tidy = ["uvx", "--from", "clang-tidy==23.1.4", "clang-tidy"]
    target = ["--extra-arg=--target=x86_64-w64-windows-gnu"] if sys.platform == "win32" else []
    core = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "core" / "src").glob("*.cpp"))
    fuzz = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "fuzz").glob("*.cpp"))
    # The fuzz sources are in the compile database of build-fuzz (the fuzz step configures it).
    runs: list[list[str]] = [[*tidy, "-p", "build", *target, *core]]
    if (ROOT / "build-fuzz" / "compile_commands.json").exists():
        runs.append([*tidy, "-p", "build-fuzz", *target, *fuzz])
    out = commands(*runs)(env)
    if out.ok and len(runs) == 1:
        return Outcome(True, out.log + "\nfuzz/*.cpp not checked: no build-fuzz (run the fuzz step first)")
    return out


def _configured(build_dir: str, *options: str) -> list[list[str]]:
    """Configure `build_dir` (as in CLAUDE.md §2) unless it is configured already, then build it."""
    configure = ["cmake", "-B", build_dir, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_CXX_COMPILER=g++"]
    cmds = [] if (ROOT / build_dir / "build.ninja").exists() else [[*configure, *options]]
    return [*cmds, ["cmake", "--build", build_dir]]


def _build(env: Mapping[str, str]) -> Outcome:
    return commands(*_configured("build"))(env)


def _fuzz(env: Mapping[str, str]) -> Outcome:
    bins = ROOT / "build-fuzz" / "bin"
    return commands(
        *_configured("build-fuzz", "-DREGENCE_FUZZ=ON"),
        [bins / f"fuzz_json{EXE}", "-runs=2000000", "-seed=1", "fuzz/corpus/json"],
        [bins / f"fuzz_uci{EXE}", "-runs=30000", "-seed=1", "fuzz/corpus/uci"],
        [bins / f"fuzz_book{EXE}", "-runs=500000", "-seed=1", "fuzz/corpus/book"],
    )(env)


UV = ("uv", "run")
WIN_LINUX = ("windows-mingw", "linux-gcc")
COACH_GATE = ("--jobs", "4", "--check", "tests/data/coachbench_baseline.json")
STEPS: tuple[Step, ...] = (
    Step("build", WIN_LINUX, "configure if needed, build engine and tests", _build, True, True),
    Step("static-link", ("windows-mingw",), "only KERNEL32 and the UCRT API sets (Windows)", _static_link, True),
    Step("smoke", WIN_LINUX, "uciok, readyok, perft 5, bench = last Bench:", _smoke, True),
    Step("ruff", WIN_LINUX, "ruff check .", command(*UV, "ruff", "check", "."), True),
    Step("format", WIN_LINUX, "ruff format --check .", command(*UV, "ruff", "format", "--check", "."), True),
    Step("mypy", WIN_LINUX, "mypy --strict", command(*UV, "mypy", "regence_sdk", "tests", "tools"), True),
    Step(
        "pytest",
        WIN_LINUX,
        "default tier, C++ unit tests and the wheel in a fresh venv included",
        command(*UV, "pytest", "-q"),
        True,
    ),
    Step(
        "coachbench",
        ("linux-gcc",),
        "coaching quality gate against the baseline",
        command(*UV, "python", "-m", "tools.coachbench", "run", *COACH_GATE),
    ),
    Step("fuzz", ("windows-mingw", "fuzz"), "fuzz_json, fuzz_uci, fuzz_book with CI's run counts", _fuzz),
    Step("clang-tidy", ("clang-tidy",), "core/src and fuzz, warnings are errors", _clang_tidy),
    Step(
        "pre-commit",
        ("pre-commit",),
        "every hook on every file",
        command(*UV, "pre-commit", "run", "--all-files", "--show-diff-on-failure"),
    ),
)


def ci_jobs(workflow: Path = ROOT / ".github" / "workflows" / "ci.yml") -> dict[str, str]:
    """Job id -> job name of a workflow file."""
    text = workflow.read_text(encoding="utf-8")
    jobs = text[text.index("\njobs:\n") :]
    found = re.findall(r"^  ([A-Za-z0-9_-]+):\n(?:    .*\n)*?    name: (.+)$", jobs, flags=re.MULTILINE)
    return dict(found)


def select(steps: Sequence[Step], *, quick: bool, only: Sequence[str], skip: Sequence[str]) -> list[Step]:
    names = {s.name for s in steps}
    unknown = sorted((set(only) | set(skip)) - names)
    if unknown:
        raise ValueError(f"unknown step(s): {', '.join(unknown)}; steps: {', '.join(s.name for s in steps)}")
    chosen = [s for s in steps if (not only or s.name in only) and s.name not in skip]
    return [s for s in chosen if s.quick] if quick and not only else chosen


def toolchain_env(env: Mapping[str, str], candidates: Sequence[Path]) -> dict[str, str]:
    """`env` with those `candidates` prepended to PATH that exist, when g++, cmake or ninja is missing from it."""
    out = dict(env)
    path = out.get("PATH", "")
    if all(shutil.which(tool, path=path) for tool in ("g++", "cmake", "ninja")):
        return out
    extra = [str(c) for c in candidates if c.is_dir()]
    out["PATH"] = os.pathsep.join([*extra, path]) if extra else path
    return out


def winget_dirs() -> list[Path]:
    """The WinGet locations of CLAUDE.md §1."""
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    return [
        packages / "BrechtSanders.WinLibs.POSIX.UCRT_Microsoft.Winget.Source_8wekyb3d8bbwe" / "mingw64" / "bin",
        packages / "Ninja-build.Ninja_Microsoft.Winget.Source_8wekyb3d8bbwe",
        Path("C:/Program Files/CMake/bin"),
    ]


@dataclass(frozen=True)
class Result:
    step: Step
    ok: bool | None  # None: not run (after a failed build)
    seconds: float
    log: str


def run_steps(steps: Sequence[Step], env: Mapping[str, str], logs: Path = LOGS) -> list[Result]:
    logs.mkdir(parents=True, exist_ok=True)
    results: list[Result] = []
    stopped = False
    for step in steps:
        if stopped:
            results.append(Result(step, None, 0.0, ""))
            continue
        print(f"[localci] {step.name}: {step.what} ...", flush=True)
        started = time.monotonic()
        outcome = step.run(env)
        seconds = time.monotonic() - started
        (logs / f"{step.name}.log").write_text(outcome.log + "\n", encoding="utf-8")
        results.append(Result(step, outcome.ok, seconds, outcome.log))
        print(f"[localci] {step.name}: {'ok' if outcome.ok else 'FAILED'} ({seconds:.0f} s)", flush=True)
        stopped = step.build and not outcome.ok
    return results


def summary(results: Sequence[Result], jobs: Mapping[str, str]) -> str:
    lines = ["", "| Step | Stands in for | Result | Time |", "|---|---|---|---|"]
    for r in results:
        result = "not run" if r.ok is None else "ok" if r.ok else "**FAILED**"
        names = ", ".join(jobs.get(j, j) for j in r.step.jobs)
        lines.append(f"| {r.step.name} | {names} | {result} | {r.seconds:.0f} s |")
    for r in results:
        if r.ok is False:
            tail = r.log.strip().splitlines()[-TAIL_LINES:]
            lines += ["", f"--- {r.step.name} (end of .cache/localci/{r.step.name}.log) ---", *tail]
    lines += ["", "Not run here:"]
    lines += [f"- {jobs.get(j, j)}: {why}" for j, why in NOT_HERE.items()]
    lines += [f"- part of {jobs.get(j, j)}: {why}" for j, why in PARTLY.items()]
    passed = sum(1 for r in results if r.ok)
    verdict = "PASS" if passed == len(results) else "FAIL"
    lines += ["", f"Local CI: {verdict} ({passed}/{len(results)} steps)"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.localci", description=__doc__.split("\n")[0])
    parser.add_argument("--quick", action="store_true", help="build, smoke check, lint, types and pytest only")
    parser.add_argument("--only", nargs="+", default=[], metavar="STEP")
    parser.add_argument("--skip", nargs="+", default=[], metavar="STEP")
    parser.add_argument("--list", action="store_true", help="print the steps and exit")
    args = parser.parse_args(argv)
    jobs = ci_jobs()
    if args.list:
        for s in STEPS:
            mark = " (quick)" if s.quick else ""
            print(f"{s.name:12} {s.what}{mark}; CI: {', '.join(jobs.get(j, j) for j in s.jobs)}")
        return 0
    try:
        steps = select(STEPS, quick=args.quick, only=args.only, skip=args.skip)
    except ValueError as exc:
        print(f"tools.localci: {exc}", file=sys.stderr)
        return 2
    if sys.platform != "win32":
        steps = [s for s in steps if s.name != "static-link"]
    results = run_steps(steps, toolchain_env(os.environ, winget_dirs()))
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # a cp1252 console cannot print the ellipsis
    print(summary(results, jobs))
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
