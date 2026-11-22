"""Unattended SPRT campaign: a list of SPRTs played in resumable chunks, results pushed to git (ARCHITECTURE §9.6).

uv run python -m tools.campaign run [--campaign NAME] [--concurrency N] [--syzygy DIR] [--no-push]
uv run python -m tools.campaign status [--campaign NAME]

A campaign survives anything that stops it (reboot, sleep, a closed console): run the same command again and it
continues where it stopped. Every job plays chunks of `CHUNK_ROUNDS` colour-reversed pairs; each chunk is a separate
fastchess run with its own opening seed, so an interrupted chunk keeps its complete pairs and the next run starts a
new chunk. After every chunk the SPRT is evaluated on all pairs of the job (tools.sprt), and the status is committed
to the results branch, so progress can be followed from any clone with `git fetch`.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tools.build import BenchGuardError, BuiltEngine, build_ref, run_bench
from tools.fetch import CACHE, EXE, REPO_ROOT, ensure_book, ensure_fastchess, sha256_of
from tools.match import ADJUDICATION, ALPHA, BETA, BOUNDS, OPENING_SEED, TIME_CONTROLS, default_concurrency
from tools.match import engine_options as fastchess_options
from tools.pgn import pair_points, parse_pgn
from tools.pins import SPRT_BOOK
from tools.proc import spawn_tied
from tools.sprt import Pentanomial, Verdict, elo_interval, llr, sprt_bounds, verdict

CAMPAIGNS = REPO_ROOT / "tools" / "campaigns"
SYZYGY_345_PINS = REPO_ROOT / "tools" / "syzygy_345.json"
SYZYGY_URL = "https://tablebase.lichess.ovh/tables/standard"
SYZYGY_PLACEHOLDER = "{syzygy}"
ON_WINDOWS = sys.platform == "win32"  # a plain bool: mypy on Linux must still check the Windows-only path
CHUNK_ROUNDS = 200  # 400 games: at most this much play is lost or repeated when a run is interrupted
DOWNLOAD_ATTEMPTS = 3

_SHA = r"^[0-9a-f]{40}$"
_SHA256 = r"^[0-9a-f]{64}$"
_CHUNK = re.compile(r"^chunk-(\d{4})$")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EngineSpec(_Frozen):
    bench: int = Field(gt=0)
    win32_sha256: str | None = Field(default=None, pattern=_SHA256)  # prebuilt binary on the engines branch


class Job(_Frozen):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str
    base: str = Field(pattern=_SHA)
    dev: str = Field(pattern=_SHA)
    bounds: Literal["gainer", "nonreg"]
    tc: Literal["stc", "ltc"] = "stc"
    dev_options: tuple[str, ...] = ()
    base_options: tuple[str, ...] = ()
    max_games: int = Field(default=80_000, gt=0)


class Campaign(_Frozen):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]+$")
    engines_branch: str
    results_branch: str
    engines: dict[str, EngineSpec]
    jobs: tuple[Job, ...]
    chunk_rounds: int = Field(default=CHUNK_ROUNDS, gt=0)


class JobStatus(_Frozen):
    id: str
    title: str
    state: Literal["pending", "running", "done"]
    verdict: str | None = None  # H0 / H1 / inconclusive, once done
    games: int = 0
    unpaired_games: int = 0
    chunks: int = 0
    pentanomial: tuple[int, ...] = (0, 0, 0, 0, 0)
    elo: float | None = None
    elo_95: tuple[float, float] | None = None
    llr: float = 0.0
    llr_bounds: tuple[float, float]
    bounds_elo: tuple[float, float]


# --------------------------------------------------------------------------------------------- campaign file


def load_campaign(path: Path) -> Campaign:
    c = Campaign.model_validate_json(path.read_text(encoding="utf-8"))
    ids = [j.id for j in c.jobs]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: duplicate job ids")
    for j in c.jobs:
        for sha in (j.base, j.dev):
            if sha not in c.engines:
                raise ValueError(f"{path}: job {j.id} uses engine {sha[:12]} that is not listed in 'engines'")
        fastchess_options([*j.dev_options, *j.base_options])  # raises on a malformed NAME=VALUE
    return c


def campaign_files(name: str | None = None, directory: Path = CAMPAIGNS) -> list[Path]:
    """The named campaign, or every campaign in name order (older campaigns finish first)."""
    if name:
        return [directory / f"{name}.json"]
    files = sorted(directory.glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no campaign in {directory}")
    return files


def campaign_finished(c: Campaign, root: Path) -> bool:
    return all((root / c.name / j.id / "done").exists() for j in c.jobs)


def threads_of(options: Sequence[str]) -> int:
    """The `Threads=N` value among UCI options (1 when absent)."""
    for opt in options:
        name, _, value = opt.partition("=")
        if name.strip().lower() == "threads":
            return max(1, int(value))
    return 1


def job_concurrency(job: Job, cores: int) -> int:
    """Games at once: an engine with N threads occupies N cores while it thinks (no pondering)."""
    return max(1, cores // max(threads_of(job.dev_options), threads_of(job.base_options)))


def needs_syzygy(job: Job) -> bool:
    return any(SYZYGY_PLACEHOLDER in o for o in (*job.dev_options, *job.base_options))


def resolve_options(options: Sequence[str], syzygy: Path | None) -> list[str]:
    out = []
    for o in options:
        if SYZYGY_PLACEHOLDER in o:
            if syzygy is None:
                raise ValueError(f"option {o!r} needs the tablebase directory")
            o = o.replace(SYZYGY_PLACEHOLDER, str(syzygy))
        out.append(o)
    return out


# --------------------------------------------------------------------------------------------- statistics


def chunk_dirs(job_dir: Path) -> list[Path]:
    if not job_dir.is_dir():
        return []
    return sorted(p for p in job_dir.iterdir() if p.is_dir() and _CHUNK.match(p.name))


def next_chunk_index(job_dir: Path) -> int:
    """Index of the chunk to play next: after the last one, or the last one again when it holds no game."""
    chunks = chunk_dirs(job_dir)
    if not chunks:
        return 0
    last = chunks[-1]
    pgn = last / "games.pgn"
    index = int(_CHUNK.match(last.name).group(1))  # type: ignore[union-attr]  # chunk_dirs() keeps matches only
    if not pgn.exists() or not parse_pgn(pgn.read_text(encoding="utf-8")):
        shutil.rmtree(last)
        return index
    return index + 1


def tally(job_dir: Path) -> tuple[Pentanomial, int]:
    """Pentanomial of `dev` over every chunk (pairs never span chunks) and the number of unpaired games."""
    total = Pentanomial((0, 0, 0, 0, 0))
    unpaired = 0
    for chunk in chunk_dirs(job_dir):
        pgn = chunk / "games.pgn"
        if not pgn.exists():
            continue
        paired = pair_points(parse_pgn(pgn.read_text(encoding="utf-8")), "dev")
        total = total + Pentanomial.from_pair_points(paired.points)
        unpaired += paired.unpaired
    return total, unpaired


def job_status(job: Job, job_dir: Path, state: Literal["pending", "running", "done"]) -> JobStatus:
    elo0, elo1 = BOUNDS[job.bounds]
    bounds = sprt_bounds(ALPHA, BETA)
    penta, unpaired = tally(job_dir)
    value = llr(penta, elo0, elo1)
    decided = verdict(value, bounds)
    final: str | None = None
    if decided is not Verdict.CONTINUE:
        final = decided.value
    elif penta.games >= job.max_games:
        final = "inconclusive"
    est = elo_interval(penta) if penta.pairs else None
    return JobStatus(
        id=job.id,
        title=job.title,
        state="done" if final is not None else state,
        verdict=final,
        games=penta.games,
        unpaired_games=unpaired,
        chunks=len(chunk_dirs(job_dir)),
        pentanomial=penta.counts,
        elo=None if est is None else est.elo,
        elo_95=None if est is None else (est.lower, est.upper),
        llr=value,
        llr_bounds=bounds,
        bounds_elo=(elo0, elo1),
    )


# --------------------------------------------------------------------------------------------- engines, tables


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _engines_from_branch(c: Campaign) -> None:
    """Copies the prebuilt binaries of the campaign from the engines branch (one fetch, SHA-256 checked)."""
    missing = [s for s, e in c.engines.items() if e.win32_sha256 and not _engine_path(s).exists()]
    if not ON_WINDOWS or not missing:
        return
    ref = f"refs/remotes/origin/{c.engines_branch}"
    _git(REPO_ROOT, "fetch", "-q", "origin", f"+refs/heads/{c.engines_branch}:{ref}")
    for sha in missing:
        dest = _engine_path(sha)
        blob = subprocess.run(
            ["git", "cat-file", "blob", f"{ref}:{dest.name}"], cwd=REPO_ROOT, capture_output=True, check=False
        )
        if blob.returncode != 0:
            print(f"{dest.name} is not on {c.engines_branch}; it will be built", file=sys.stderr)
            continue
        got = hashlib.sha256(blob.stdout).hexdigest()
        if got != c.engines[sha].win32_sha256:
            raise RuntimeError(f"{dest.name}: SHA-256 {got} differs from the campaign pin")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob.stdout)


def _engine_path(sha: str) -> Path:
    return CACHE / "engines" / f"regence-{sha[:12]}{EXE}"


def ensure_engine(sha: str, spec: EngineSpec) -> BuiltEngine:
    """The engine of `sha` (prebuilt or built from source), checked against its bench."""
    path = _engine_path(sha)
    if not path.exists():
        return build_ref(sha, spec.bench)
    bench = run_bench(path)
    if bench != spec.bench:
        raise BenchGuardError(f"{path.name}: bench {bench} differs from the expected {spec.bench}")
    return BuiltEngine(ref=sha[:12], sha=sha, path=path, bench=bench)


def syzygy_pins() -> dict[str, tuple[int, str]]:
    raw = json.loads(SYZYGY_345_PINS.read_text(encoding="utf-8"))
    return {name: (int(size), str(sha)) for name, (size, sha) in raw.items()}


def syzygy_url(name: str) -> str:
    return f"{SYZYGY_URL}/3-4-5-{'wdl' if name.endswith('.rtbw') else 'dtz'}/{name}"


def ensure_syzygy_345() -> Path:
    """All 3-, 4- and 5-piece Syzygy tables (about 1 GB, SHA-256 checked) in `.cache/syzygy-345`."""
    dest_dir = CACHE / "syzygy-345"
    dest_dir.mkdir(parents=True, exist_ok=True)
    pins = syzygy_pins()
    for i, (name, (size, sha)) in enumerate(sorted(pins.items()), 1):
        dest = dest_dir / name
        if dest.exists() and dest.stat().st_size == size and sha256_of(dest) == sha:
            continue
        print(f"tablebases {i}/{len(pins)}: {name}", file=sys.stderr)
        for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
            partial = dest.with_name(name + ".part")
            try:
                with urllib.request.urlopen(syzygy_url(name), timeout=120) as response, partial.open("wb") as out:
                    shutil.copyfileobj(response, out)
            except OSError as e:
                if attempt == DOWNLOAD_ATTEMPTS:
                    raise
                print(f"  retry after {e}", file=sys.stderr)
                continue
            got = sha256_of(partial)
            if got != sha:
                raise RuntimeError(f"{name}: SHA-256 {got} differs from the pin {sha}")
            partial.replace(dest)
            break
    return dest_dir


# --------------------------------------------------------------------------------------------- playing


def _keep_awake() -> None:
    """Stops Windows from sleeping while the campaign runs (released when the process exits)."""
    if sys.platform == "win32":
        import ctypes

        es_continuous, es_system_required = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required)


def fastchess_args(
    job: Job, dev: BuiltEngine, base: BuiltEngine, options: tuple[list[str], list[str]], chunk: Path, index: int,
    concurrency: int, book: Path, rounds: int = CHUNK_ROUNDS,
) -> list[str]:  # fmt: skip
    tc = TIME_CONTROLS[job.tc]
    dev_options, base_options = options
    return [
        "-engine", f"cmd={dev.path}", "name=dev", *fastchess_options(dev_options),
        "-engine", f"cmd={base.path}", "name=base", *fastchess_options(base_options),
        "-each", f"tc={tc.tc}", f"option.Hash={tc.hash_mb}", "proto=uci",
        "-openings", f"file={book}", "format=epd", "order=random",
        "-srand", str(OPENING_SEED + index),
        "-rounds", str(rounds), "-repeat",
        "-concurrency", str(concurrency),
        *ADJUDICATION,
        "-recover",
        "-config", f"outname={chunk / 'config.json'}",
        "-pgnout", f"file={chunk / 'games.pgn'}", "notation=san",
    ]  # fmt: skip


def play_chunk(args: list[str], chunk: Path) -> int:
    chunk.mkdir(parents=True, exist_ok=True)
    cmd = [str(ensure_fastchess()), *args]
    with (chunk / "fastchess.log").open("a", encoding="utf-8") as log:
        log.write(f"# {' '.join(cmd)}\n")
        log.flush()
        proc = spawn_tied(cmd, stdout=log, stderr=subprocess.STDOUT)
        return proc.wait()


class Publisher:
    """Commits the campaign's status files to the results branch through a dedicated worktree and pushes them."""

    def __init__(self, campaign: Campaign, enabled: bool) -> None:
        self.c = campaign
        self.enabled = enabled
        self.tree = CACHE / "results-worktree"

    def _prepare(self) -> None:
        branch = self.c.results_branch
        remote = _git(REPO_ROOT, "ls-remote", "--heads", "origin", branch).strip()
        if not (self.tree / ".git").exists():
            _git(REPO_ROOT, "worktree", "prune")
            _git(REPO_ROOT, "worktree", "add", "-f", "--detach", str(self.tree))
            if not remote:
                _git(self.tree, "checkout", "-q", "--orphan", branch)
                _git(self.tree, "rm", "-rfq", "--ignore-unmatch", ".")
        if remote:
            _git(self.tree, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
            _git(self.tree, "checkout", "-q", "-B", branch, f"origin/{branch}")

    def publish(self, files: dict[str, bytes], message: str) -> None:
        if not self.enabled:
            return
        try:
            self._prepare()
            for rel, data in files.items():
                path = self.tree / self.c.name / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            _git(self.tree, "add", "-A", self.c.name)
            if not _git(self.tree, "status", "--porcelain", self.c.name).strip():
                return
            identity = (
                []
                if _has_config(self.tree)
                else ["-c", "user.name=regence campaign", "-c", "user.email=campaign@regence.invalid"]
            )
            subprocess.run(
                ["git", *identity, "commit", "-q", "-m", message], cwd=self.tree, check=True, capture_output=True
            )
            _git(self.tree, "push", "-q", "origin", f"HEAD:refs/heads/{self.c.results_branch}")
        except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
            print(f"warning: results not pushed ({e}); they stay in {CACHE / 'campaigns'}", file=sys.stderr)


def _has_config(tree: Path) -> bool:
    proc = subprocess.run(["git", "config", "--get", "user.email"], cwd=tree, capture_output=True, check=False)
    return proc.returncode == 0


def _status_file(c: Campaign, statuses: dict[str, JobStatus], current: str | None, cores: int) -> bytes:
    doc = {
        "campaign": c.name,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "running": current,
        "concurrency": cores,
        "platform": sys.platform,
        "jobs": [s.model_dump(mode="json") for s in statuses.values()],
    }
    return (json.dumps(doc, indent=2) + "\n").encode("utf-8")


def _games_gz(job_dir: Path) -> bytes:
    text = "".join(
        (chunk / "games.pgn").read_text(encoding="utf-8")
        for chunk in chunk_dirs(job_dir)
        if (chunk / "games.pgn").exists()
    )
    return gzip.compress(text.encode("utf-8"), mtime=0)


def run(c: Campaign, cores: int, syzygy: Path | None, push: bool) -> int:
    _keep_awake()
    if campaign_finished(c, CACHE / "campaigns"):
        print(f"campaign {c.name}: every job is done")
        return 0
    root = CACHE / "campaigns" / c.name
    publisher = Publisher(c, push)
    statuses = {j.id: job_status(j, root / j.id, "pending") for j in c.jobs}
    publisher.publish({"status.json": _status_file(c, statuses, None, cores)}, f"{c.name}: start")
    book = ensure_book(SPRT_BOOK)
    _engines_from_branch(c)
    for job in c.jobs:
        job_dir = root / job.id
        if (job_dir / "done").exists():
            continue
        if needs_syzygy(job) and syzygy is None:
            syzygy = ensure_syzygy_345()
        dev, base = ensure_engine(job.dev, c.engines[job.dev]), ensure_engine(job.base, c.engines[job.base])
        options = (resolve_options(job.dev_options, syzygy), resolve_options(job.base_options, syzygy))
        concurrency = job_concurrency(job, cores)
        status = job_status(job, job_dir, "running")
        while status.state != "done":
            statuses[job.id] = status
            publisher.publish({"status.json": _status_file(c, statuses, job.id, cores)}, f"{c.name}: {job.id} running")
            index = next_chunk_index(job_dir)
            chunk = job_dir / f"chunk-{index:04d}"
            print(f"[{time.strftime('%H:%M')}] {job.id}: chunk {index}, {status.games} games, LLR {status.llr:+.2f}")
            code = play_chunk(
                fastchess_args(job, dev, base, options, chunk, index, concurrency, book, c.chunk_rounds), chunk
            )
            if code != 0:
                print(f"fastchess exited with {code}; see {chunk / 'fastchess.log'}", file=sys.stderr)
                return code
            status = job_status(job, job_dir, "running")
        statuses[job.id] = status
        summary = status.model_dump(mode="json") | {
            "base": job.base,
            "dev": job.dev,
            "tc": TIME_CONTROLS[job.tc].tc,
            "options": {"dev": list(job.dev_options), "base": list(job.base_options)},
            "bench": {"dev": c.engines[job.dev].bench, "base": c.engines[job.base].bench},
        }
        files = {
            "status.json": _status_file(c, statuses, None, cores),
            f"{job.id}.json": (json.dumps(summary, indent=2) + "\n").encode("utf-8"),
            f"{job.id}.pgn.gz": _games_gz(job_dir),
        }
        publisher.publish(files, f"{c.name}: {job.id} {status.verdict}")
        (job_dir / "done").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, indent=2))
    print(f"campaign {c.name} finished")
    return 0


def print_status(c: Campaign) -> None:
    root = CACHE / "campaigns" / c.name
    for j in c.jobs:
        s = job_status(j, root / j.id, "pending")
        elo = "" if s.elo is None else f"  Elo {s.elo:+.1f}"
        print(f"{j.id:20} {s.state:8} {s.verdict or '':12} games {s.games:6}  LLR {s.llr:+.2f}{elo}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="play every unfinished job of the campaign (resumes)")
    r.add_argument("--campaign", help="one campaign of tools/campaigns (default: every campaign, in name order)")
    r.add_argument("--concurrency", type=int, default=default_concurrency(), help="cores for games")
    r.add_argument("--syzygy", type=Path, help="existing Syzygy directory (default: download 3-5 pieces)")
    r.add_argument("--no-push", action="store_true", help="keep the results local")
    s = sub.add_parser("status", help="show the local progress of the campaign")
    s.add_argument("--campaign")
    args = parser.parse_args(argv)
    campaigns = [load_campaign(path) for path in campaign_files(args.campaign)]
    if args.command == "status":
        for campaign in campaigns:
            print(f"== {campaign.name}")
            print_status(campaign)
        return 0
    try:
        for campaign in campaigns:
            code = run(campaign, args.concurrency, args.syzygy, not args.no_push)
            if code != 0:
                return code
        return 0
    except BenchGuardError as e:
        print(f"bench guard: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted; run the same command again to continue", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
