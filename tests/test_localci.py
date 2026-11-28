"""tools.localci: the local stand-in for the CI workflow (no GitHub Actions minutes needed)."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from tools import localci
from tools.localci import (
    NOT_HERE,
    PARTLY,
    STEPS,
    Outcome,
    Step,
    ci_jobs,
    command,
    docker_command,
    run_steps,
    select,
    smoke_problems,
    summary,
    toolchain_env,
    unexpected_dlls,
)


def test_every_ci_job_runs_here_or_says_why_not() -> None:
    """A new CI job must get a local step or a reason in NOT_HERE; a renamed one must not leave stale names."""
    jobs = set(ci_jobs())
    covered = {job for step in STEPS for job in step.jobs}
    assert jobs == covered | set(NOT_HERE)
    assert covered.isdisjoint(NOT_HERE)
    assert set(NOT_HERE) == {"release"}
    # A job covered only in part on the host is completed by a Docker step (--linux).
    docker = {s.name: s for s in STEPS if s.docker}
    assert set(docker) == {"linux", "sanitizers", "libfuzzer"}
    for job, (_why, step) in PARTLY.items():
        assert job in docker[step].jobs


def test_ci_jobs_reads_ids_and_names(tmp_path: Path) -> None:
    workflow = tmp_path / "ci.yml"
    workflow.write_text(
        "name: CI\non:\n  push:\n\njobs:\n  first:\n    runs-on: x\n    name: First job\n    steps:\n"
        "      - name: a step\n        run: echo\n  second:\n    name: Second (job)\n",
        encoding="utf-8",
    )
    assert ci_jobs(workflow) == {"first": "First job", "second": "Second (job)"}


def test_step_names_are_unique_and_quick_is_a_subset() -> None:
    names = [s.name for s in STEPS]
    assert len(names) == len(set(names))
    plain = [s.name for s in select(STEPS, quick=False, only=[], skip=[])]
    assert not {"linux", "sanitizers", "libfuzzer"} & set(plain)  # Docker steps only with --linux
    quick = [s.name for s in select(STEPS, quick=True, only=[], skip=[])]
    assert quick == ["build", "static-link", "smoke", "ruff", "format", "mypy", "pytest"]
    assert [s.name for s in STEPS if s.build] == ["build"]


def test_select_only_skip_and_unknown_names() -> None:
    assert [s.name for s in select(STEPS, quick=False, only=["fuzz", "ruff"], skip=[])] == ["ruff", "fuzz"]
    assert "coachbench" not in [s.name for s in select(STEPS, quick=False, only=[], skip=["coachbench"])]
    # --only wins over --quick: a step outside the quick set can still be asked for.
    assert [s.name for s in select(STEPS, quick=True, only=["clang-tidy"], skip=[])] == ["clang-tidy"]
    linux = [s.name for s in select(STEPS, quick=False, only=[], skip=[], linux=True)]
    assert linux[-3:] == ["linux", "sanitizers", "libfuzzer"]
    assert [s.name for s in select(STEPS, quick=False, only=["libfuzzer"], skip=[])] == ["libfuzzer"]
    with pytest.raises(ValueError, match="unknown step"):
        select(STEPS, quick=False, only=["nope"], skip=[])
    with pytest.raises(ValueError, match="unknown step"):
        select(STEPS, quick=False, only=[], skip=["nope"])


def test_command_passes_on_exit_zero_and_keeps_the_output() -> None:
    env = dict(os.environ)
    ok = command(sys.executable, "-c", "print('hello')")(env)
    assert ok.ok
    assert "hello" in ok.log
    bad = command(sys.executable, "-c", "import sys; print('boom'); sys.exit(3)")(env)
    assert not bad.ok
    assert "boom" in bad.log
    assert "exit code 3" in bad.log
    missing = command("no-such-program-regence")(env)
    assert not missing.ok
    assert "command not found" in missing.log


def _step(name: str, ok: bool, *, build: bool = False) -> Step:
    def run(env: Mapping[str, str]) -> Outcome:
        return Outcome(ok, f"log of {name}\nlast line of {name}")

    return Step(name, ("windows-mingw",), name, run, build=build)


def test_run_steps_goes_on_after_a_failure_but_not_after_a_failed_build(tmp_path: Path) -> None:
    results = run_steps([_step("a", True), _step("b", False), _step("c", True)], {}, logs=tmp_path)
    assert [r.ok for r in results] == [True, False, True]
    assert (tmp_path / "b.log").read_text(encoding="utf-8").startswith("log of b")
    stopped = run_steps([_step("build", False, build=True), _step("d", True)], {}, logs=tmp_path)
    assert [r.ok for r in stopped] == [False, None]


def test_summary_names_the_ci_jobs_failures_and_what_does_not_run_here(tmp_path: Path) -> None:
    results = run_steps([_step("a", True), _step("b", False)], {}, logs=tmp_path)
    text = summary(results, {"windows-mingw": "Windows job", "sanitizers": "Sanitizer job"})
    assert "| a | Windows job | ok |" in text
    assert "| b | Windows job | **FAILED** |" in text
    assert "last line of b" in text  # the end of the failed step's log
    assert "last line of a" not in text
    assert "- Sanitizer job: needs Docker (--linux)" in text
    assert text.rstrip().endswith("Local CI: FAIL (1/2 steps)")
    passed = summary(run_steps([_step("a", True)], {}, logs=tmp_path), {})
    assert passed.rstrip().endswith("Local CI: PASS (1/1 steps)")


def test_not_run_here_follows_the_selected_steps(tmp_path: Path) -> None:
    jobs = ci_jobs()
    host = run_steps([_step("a", True)], {}, logs=tmp_path)
    text = summary(host, jobs)
    assert "- Linux ASan + UBSan (GCC): needs Docker (--linux)" in text
    assert "- Release (tag v*): runs only for a tag" in text
    # A job with a host step that was not chosen says so instead of asking for Docker.
    assert "- Pre-commit (format, whitespace, line endings): step not chosen: pre-commit" in text
    assert "- clang-tidy 23.1.4: step not chosen: clang-tidy" in text

    def fake(name: str) -> Step:
        real = next(s for s in STEPS if s.name == name)
        return Step(real.name, real.jobs, real.what, lambda env: Outcome(True), docker=real.docker)

    full = run_steps([fake(n) for n in ("pytest", "fuzz", "linux", "sanitizers", "libfuzzer")], {}, logs=tmp_path)
    text = summary(full, jobs)
    assert "ASan + UBSan (GCC):" not in text
    assert "part of Fuzzing" not in text  # libfuzzer completes the fuzz job
    partial = summary(run_steps([fake("fuzz")], {}, logs=tmp_path), jobs)
    assert "- part of Fuzzing (libFuzzer + ASan/UBSan, Clang): " in partial


def test_docker_command_copies_the_tree_and_runs_the_job_script() -> None:
    argv = docker_command("sanitizers", "regence-localci:ubuntu-24.04")
    assert argv[:3] == ["docker", "run", "--rm"]
    # A fixed name, so a container left behind by a killed run is removed before the next one.
    assert argv[argv.index("--name") + 1] == "regence-localci-sanitizers"
    assert f"{localci.ROOT}:/src:ro" in argv
    assert "regence-localci:ubuntu-24.04" in argv
    script = argv[-1]
    for excluded in (".venv", "build", ".cache"):
        assert f"--exclude=./{excluded}" in script
    assert script.endswith("bash /work/tools/localci_linux.sh sanitizers")
    assert any(a.endswith(":/out") for a in argv)  # sanitizer logs and fuzz artifacts come back


def _fake_docker(code: str) -> tuple[str, ...]:
    """A stand-in for the docker CLI: a Python process that runs `code` (`docker info` arguments are ignored)."""
    return (sys.executable, "-c", code)


def test_docker_problem_tells_a_missing_cli_from_a_stopped_daemon() -> None:
    env = dict(os.environ)
    assert localci.docker_problem(env, _fake_docker("print('29.9.3')")) is None
    missing = localci.docker_problem(env, ("no-such-docker-regence",))
    assert missing is not None
    assert missing.startswith("command not found: docker")
    # Docker Desktop installed but not started: `docker info` fails and its error is kept under the hint.
    error = "failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine"
    stopped = localci.docker_problem(env, _fake_docker(f"import sys; sys.exit({error!r})"))
    assert stopped is not None
    assert stopped.startswith("the Docker daemon is not running")
    assert "start Docker Desktop" in stopped
    assert error in stopped


def test_docker_problem_gives_up_on_a_daemon_that_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(localci, "DOCKER_INFO_TIMEOUT_S", 0.5)
    hung = localci.docker_problem(dict(os.environ), _fake_docker("import time; time.sleep(30)"))
    assert hung is not None
    assert hung.startswith("the Docker daemon does not answer")


def test_a_docker_step_without_a_daemon_fails_before_docker_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """No `docker build` or `docker run` (and no raw pipe error) when the daemon is down."""
    calls: list[str] = []

    def build(env: Mapping[str, str]) -> Outcome:
        calls.append("build")
        return Outcome(True)

    monkeypatch.setattr(localci, "docker_problem", lambda env: "the Docker daemon is not running: start it")
    monkeypatch.setattr(localci, "_ubuntu_image", build)
    out = localci.docker_job("sanitizers", localci.UBUNTU_IMAGE)(dict(os.environ))
    assert out == Outcome(False, "the Docker daemon is not running: start it")
    assert calls == []


def test_unexpected_dlls_follow_the_static_linking_rule() -> None:
    objdump = (
        "\tDLL Name: KERNEL32.dll\n\tDLL Name: api-ms-win-crt-runtime-l1-1-0.dll\n"
        "\tDLL Name: api-ms-win-crt-stdio-l1-1-0.dll\n"
    )
    assert unexpected_dlls(objdump) == []
    assert unexpected_dlls(objdump + "\tDLL Name: libstdc++-6.dll\n\tDLL Name: libwinpthread-1.dll\n") == [
        "libstdc++-6.dll",
        "libwinpthread-1.dll",
    ]


GOOD = 'id name Regence\nuciok\nreadyok\nperft {"depth":5,"nodes":4865609}\nbench {"depth":10,"nodes":500127}\n'


def test_smoke_problems() -> None:
    assert smoke_problems(GOOD, 500127) == []
    assert smoke_problems(GOOD, None) == []  # no recorded Bench: line: any bench is accepted
    assert smoke_problems(GOOD.replace("readyok\n", ""), 500127) == ["no readyok"]
    assert smoke_problems(GOOD.replace("4865609", "4865608"), 500127) == ["perft 5 is not 4,865,609"]
    assert smoke_problems(GOOD.replace("bench {", "xbench {"), 500127) == ["no bench line"]
    (problem,) = smoke_problems(GOOD, 500128)
    assert problem.startswith("bench 500,127 differs from the last recorded Bench: 500,128")


def test_the_last_recorded_bench_is_the_engines() -> None:
    """The newest `Bench:` line of the history is what master's engine gives (the smoke step's reference)."""
    assert localci.last_recorded_bench() == 500127


def test_toolchain_env_adds_existing_dirs_only_when_a_tool_is_missing(tmp_path: Path) -> None:
    present = tmp_path / "bin"
    present.mkdir()
    absent = tmp_path / "missing"
    env = toolchain_env({"PATH": str(tmp_path / "empty")}, [present, absent])
    assert env["PATH"].split(os.pathsep)[0] == str(present)
    assert str(absent) not in env["PATH"]


def test_list_prints_every_step(capsys: pytest.CaptureFixture[str]) -> None:
    assert localci.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert [line.split()[0] for line in out.splitlines()] == [s.name for s in STEPS]
    assert "Windows (MinGW-w64 GCC, static)" in out


def test_bad_step_name_is_exit_code_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert localci.main(["--only", "nope"]) == 2
    assert "unknown step" in capsys.readouterr().err
