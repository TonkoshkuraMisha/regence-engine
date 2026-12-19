"""Unattended match campaign: SPRTs and gauntlets played in resumable chunks, results pushed to git (ARCHITECTURE §9.6).

uv run python -m tools.campaign run [--campaign NAME] [--concurrency N] [--syzygy DIR] [--no-push]
uv run python -m tools.campaign status [--campaign NAME]
uv run python -m tools.campaign prepare DRAFT.json [--push]   (on the development machine)
uv run python -m tools.campaign results   (what the campaigns pushed to the results branch)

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
import io
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, field_validator

from tools.build import BenchGuardError, BuiltEngine, build_ref, expected_bench, run_bench
from tools.fetch import CACHE, EXE, REPO_ROOT, ensure_anchor, ensure_book, ensure_fastchess, sha256_of
from tools.match import (
    ADJUDICATION,
    ALPHA,
    BETA,
    BOUNDS,
    GAUNTLET_TC,
    OPENING_SEED,
    TIME_CONTROLS,
    default_concurrency,
    threads_of,
)
from tools.match import engine_options as fastchess_options
from tools.pgn import pair_points, parse_pgn
from tools.pins import ANCHORS, GAUNTLET_BOOK, SPRT_BOOK, Anchor
from tools.proc import spawn_tied
from tools.sprt import AnchorResult, Pentanomial, Verdict, elo_interval, fit_rating, llr, los, sprt_bounds, verdict

CAMPAIGNS = REPO_ROOT / "tools" / "campaigns"
SYZYGY_345_PINS = REPO_ROOT / "tools" / "syzygy_345.json"
SYZYGY_URL = "https://tablebase.lichess.ovh/tables/standard"
SYZYGY_PLACEHOLDER = "{syzygy}"
REPO_PLACEHOLDER = "{repo}"  # the root of the clone that runs the campaign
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


class AnchorBinary(_Frozen):
    win32_sha256: str = Field(pattern=_SHA256)  # `anchor-<name>.exe` on the engines branch


class Job(_Frozen):
    """An SPRT between two commits."""

    kind: Literal["sprt"] = "sprt"
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str
    base: str = Field(pattern=_SHA)
    dev: str = Field(pattern=_SHA)
    bounds: Literal["gainer", "nonreg"]
    tc: Literal["stc", "ltc"] = "stc"
    dev_options: tuple[str, ...] = ()
    base_options: tuple[str, ...] = ()
    max_games: int = Field(default=80_000, gt=0)


class GauntletJob(_Frozen):
    """One commit with its options against the rating anchors (ARCHITECTURE §9.4)."""

    kind: Literal["gauntlet"]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str
    engine: str = Field(pattern=_SHA)
    options: tuple[str, ...] = ()
    anchors: tuple[str, ...] = ()  # names of tools.pins.ANCHORS; empty = all
    pairs: int = Field(default=200, gt=0)  # complete pairs per anchor
    # "book": the SPRT opening book; "startpos": every game from the initial position (bots with a human book)
    openings: Literal["book", "startpos"] = "book"


def _job_kind(v: Any) -> str:
    if isinstance(v, dict):
        return str(v.get("kind", "sprt"))
    return str(getattr(v, "kind", "sprt"))


AnyJob = Annotated[
    Annotated[Job, Tag("sprt")] | Annotated[GauntletJob, Tag("gauntlet")],
    Discriminator(_job_kind),
]


class Campaign(_Frozen):
    name: str = Field(pattern=r"^[A-Za-z0-9._-]+$")
    engines_branch: str
    results_branch: str
    engines: dict[str, EngineSpec]
    anchors: dict[str, AnchorBinary] = {}
    jobs: tuple[AnyJob, ...]
    chunk_rounds: int = Field(default=CHUNK_ROUNDS, gt=0)
    # Repository files the jobs read (e.g. a book through {repo}): relative path -> SHA-256, checked before playing.
    files: dict[str, str] = {}

    @field_validator("files")
    @classmethod
    def _files_are_sha256(cls, v: dict[str, str]) -> dict[str, str]:
        for rel, digest in v.items():
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError(f"pinned file {rel}: expected a lowercase hex sha256, got {digest!r}")
        return v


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


class AnchorTally(_Frozen):
    rating: float
    pentanomial: tuple[int, ...]
    score: float | None


class GauntletStatus(_Frozen):
    id: str
    title: str
    kind: Literal["gauntlet"] = "gauntlet"
    state: Literal["pending", "running", "done"]
    games: int = 0
    unpaired_games: int = 0
    chunks: int = 0
    min_pairs: int = 0
    anchors: dict[str, AnchorTally]
    rating: float | None = None
    rating_95: tuple[float, float] | None = None
    sigma_stat: float | None = None
    sigma_anchor: float | None = None
    flagged: tuple[str, ...] = ()


# --------------------------------------------------------------------------------------------- campaign file


def load_campaign(path: Path) -> Campaign:
    c = Campaign.model_validate_json(path.read_text(encoding="utf-8"))
    ids = [j.id for j in c.jobs]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: duplicate job ids")
    known = {a.name for a in ANCHORS}
    for name in c.anchors:
        if name not in known:
            raise ValueError(f"{path}: unknown anchor {name!r} in 'anchors'")
    for j in c.jobs:
        shas = (j.base, j.dev) if isinstance(j, Job) else (j.engine,)
        for sha in shas:
            if sha not in c.engines:
                raise ValueError(f"{path}: job {j.id} uses engine {sha[:12]} that is not listed in 'engines'")
        if isinstance(j, Job):
            fastchess_options([*j.dev_options, *j.base_options])  # raises on a malformed NAME=VALUE
        else:
            fastchess_options(j.options)
            for name in j.anchors:
                if name not in known:
                    raise ValueError(f"{path}: job {j.id} uses unknown anchor {name!r}")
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


def job_concurrency(job: Job | GauntletJob, cores: int) -> int:
    """Games at once: an engine with N threads occupies N cores while it thinks (no pondering)."""
    options = [job.dev_options, job.base_options] if isinstance(job, Job) else [job.options]
    return max(1, cores // max(threads_of(o) for o in options))


def needs_syzygy(job: Job) -> bool:
    return any(SYZYGY_PLACEHOLDER in o for o in (*job.dev_options, *job.base_options))


def resolve_options(options: Sequence[str], syzygy: Path | None, *, repo: Path = REPO_ROOT) -> list[str]:
    out = []
    for o in options:
        if SYZYGY_PLACEHOLDER in o:
            if syzygy is None:
                raise ValueError(f"option {o!r} needs the tablebase directory")
            o = o.replace(SYZYGY_PLACEHOLDER, str(syzygy))
        out.append(o.replace(REPO_PLACEHOLDER, repo.as_posix()))
    return out


def verify_files(c: Campaign, repo: Path = REPO_ROOT) -> None:
    """Every pinned repository file exists with its SHA-256; a ValueError names the first that does not."""
    for rel, digest in c.files.items():
        path = repo / rel
        if not path.is_file():
            raise ValueError(f"campaign {c.name}: pinned file {rel} is missing")
        actual = sha256_of(path)
        if actual != digest:
            raise ValueError(f"campaign {c.name}: pinned file {rel} has sha256 {actual}, expected {digest}")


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


def gauntlet_anchors(job: GauntletJob) -> list[Anchor]:
    """The job's anchors in the order of tools.pins.ANCHORS."""
    return [a for a in ANCHORS if not job.anchors or a.name in job.anchors]


def gauntlet_chunk_rounds(chunk_rounds: int, n_anchors: int, *, remaining: int) -> int:
    """Rounds of the next chunk: about `chunk_rounds` pairs in all, never more than the anchors still need."""
    return max(1, min(chunk_rounds // max(1, n_anchors), remaining))


def gauntlet_status(job: GauntletJob, job_dir: Path, state: Literal["pending", "running", "done"]) -> GauntletStatus:
    """Pairs against every anchor over all chunks and the rating fitted to them."""
    anchors = gauntlet_anchors(job)
    totals = {a.name: Pentanomial((0, 0, 0, 0, 0)) for a in anchors}
    unpaired = 0
    games = 0
    for chunk in chunk_dirs(job_dir):
        pgn = chunk / "games.pgn"
        if not pgn.exists():
            continue
        played = parse_pgn(pgn.read_text(encoding="utf-8"))
        for a in anchors:
            mine = [g for g in played if a.name in (g.white, g.black)]
            games += len(mine)
            paired = pair_points(mine, "regence")
            totals[a.name] = totals[a.name] + Pentanomial.from_pair_points(paired.points)
            unpaired += paired.unpaired
    min_pairs = min(t.pairs for t in totals.values())
    results = [AnchorResult(a.name, a.rating, a.uncertainty, totals[a.name]) for a in anchors]
    fit = fit_rating(results) if any(t.pairs for t in totals.values()) else None
    return GauntletStatus(
        id=job.id,
        title=job.title,
        state="done" if min_pairs >= job.pairs else state,
        games=games,
        unpaired_games=unpaired,
        chunks=len(chunk_dirs(job_dir)),
        min_pairs=min_pairs,
        anchors={
            a.name: AnchorTally(
                rating=a.rating,
                pentanomial=totals[a.name].counts,
                score=totals[a.name].mean if totals[a.name].pairs else None,
            )
            for a in anchors
        },
        rating=None if fit is None else fit.rating,
        rating_95=None if fit is None else (fit.lower, fit.upper),
        sigma_stat=None if fit is None else fit.sigma_stat,
        sigma_anchor=None if fit is None else fit.sigma_anchor,
        flagged=() if fit is None else fit.flagged,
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


def _anchors_from_branch(c: Campaign) -> None:
    """Copies the pinned anchor binaries from the engines branch to where tools.fetch.ensure_anchor finds them."""
    missing = [n for n, a in c.anchors.items() if not (CACHE / "engines" / f"{n}{EXE}").exists()]
    if not ON_WINDOWS or not missing:
        return
    ref = f"refs/remotes/origin/{c.engines_branch}"
    _git(REPO_ROOT, "fetch", "-q", "origin", f"+refs/heads/{c.engines_branch}:{ref}")
    for name in missing:
        blob = subprocess.run(
            ["git", "cat-file", "blob", f"{ref}:anchor-{name}.exe"], cwd=REPO_ROOT, capture_output=True, check=False
        )
        if blob.returncode != 0:
            print(f"anchor-{name}.exe is not on {c.engines_branch}; it will be built", file=sys.stderr)
            continue
        got = hashlib.sha256(blob.stdout).hexdigest()
        if got != c.anchors[name].win32_sha256:
            raise RuntimeError(f"anchor-{name}.exe: SHA-256 {got} differs from the campaign pin")
        dest = CACHE / "engines" / f"{name}{EXE}"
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


def gauntlet_fastchess_args(
    job: GauntletJob, engine: BuiltEngine, anchors: list[tuple[Anchor, Path]], chunk: Path, index: int,
    concurrency: int, book: Path, rounds: int,
) -> list[str]:  # fmt: skip
    args = ["-engine", f"cmd={engine.path}", "name=regence", *fastchess_options(resolve_options(job.options, None))]
    for anchor, path in anchors:
        args += ["-engine", f"cmd={path}", f"name={anchor.name}"]  # one search thread by default
    openings = ["-openings", f"file={book}", "format=epd", "order=random"] if job.openings == "book" else []
    return [
        *args,
        "-tournament", "gauntlet", "-seeds", "1",
        "-each", f"tc={GAUNTLET_TC.tc}", f"option.Hash={GAUNTLET_TC.hash_mb}", "proto=uci",
        *openings,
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


Status = JobStatus | GauntletStatus


def _status_file(c: Campaign, statuses: dict[str, Status], current: str | None, cores: int) -> bytes:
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


def any_status(job: Job | GauntletJob, job_dir: Path, state: Literal["pending", "running", "done"]) -> Status:
    return job_status(job, job_dir, state) if isinstance(job, Job) else gauntlet_status(job, job_dir, state)


class _Runner:
    """Plays the jobs of one campaign; every chunk ends with a published status."""

    def __init__(self, c: Campaign, cores: int, syzygy: Path | None, push: bool) -> None:
        self.c = c
        self.cores = cores
        self.syzygy = syzygy
        self.root = CACHE / "campaigns" / c.name
        self.publisher = Publisher(c, push)
        self.statuses: dict[str, Status] = {j.id: any_status(j, self.root / j.id, "pending") for j in c.jobs}

    def publish(self, message: str, current: str | None, extra: dict[str, bytes] | None = None) -> None:
        files = {"status.json": _status_file(self.c, self.statuses, current, self.cores)} | (extra or {})
        self.publisher.publish(files, message)

    def chunk(self, job_id: str, args_for: Any) -> int:
        """Plays the next chunk of a job; `args_for(chunk, index)` gives the fastchess arguments."""
        job_dir = self.root / job_id
        index = next_chunk_index(job_dir)
        chunk = job_dir / f"chunk-{index:04d}"
        code = play_chunk(args_for(chunk, index), chunk)
        if code != 0:
            print(f"fastchess exited with {code}; see {chunk / 'fastchess.log'}", file=sys.stderr)
        return code

    def sprt(self, job: Job) -> int:
        job_dir = self.root / job.id
        if needs_syzygy(job) and self.syzygy is None:
            self.syzygy = ensure_syzygy_345()
        dev, base = ensure_engine(job.dev, self.c.engines[job.dev]), ensure_engine(job.base, self.c.engines[job.base])
        options = (resolve_options(job.dev_options, self.syzygy), resolve_options(job.base_options, self.syzygy))
        concurrency = job_concurrency(job, self.cores)
        book = ensure_book(SPRT_BOOK)
        status = job_status(job, job_dir, "running")
        while status.state != "done":
            self.statuses[job.id] = status
            self.publish(f"{self.c.name}: {job.id} running", job.id)
            print(f"[{time.strftime('%H:%M')}] {job.id}: {status.games} games, LLR {status.llr:+.2f}")
            code = self.chunk(
                job.id,
                lambda chunk, index: fastchess_args(
                    job, dev, base, options, chunk, index, concurrency, book, self.c.chunk_rounds
                ),
            )
            if code != 0:
                return code
            status = job_status(job, job_dir, "running")
        self.statuses[job.id] = status
        summary = status.model_dump(mode="json") | {
            "base": job.base,
            "dev": job.dev,
            "tc": TIME_CONTROLS[job.tc].tc,
            "options": {"dev": list(job.dev_options), "base": list(job.base_options)},
            "bench": {"dev": self.c.engines[job.dev].bench, "base": self.c.engines[job.base].bench},
        }
        self.finish(job.id, summary, str(status.verdict))
        return 0

    def gauntlet(self, job: GauntletJob) -> int:
        job_dir = self.root / job.id
        engine = ensure_engine(job.engine, self.c.engines[job.engine])
        anchors = [(a, ensure_anchor(a)) for a in gauntlet_anchors(job)]
        concurrency = job_concurrency(job, self.cores)
        book = ensure_book(GAUNTLET_BOOK)
        status = gauntlet_status(job, job_dir, "running")
        while status.state != "done":
            self.statuses[job.id] = status
            self.publish(f"{self.c.name}: {job.id} running", job.id)
            rating = "" if status.rating is None else f", rating {status.rating:.0f}"
            print(f"[{time.strftime('%H:%M')}] {job.id}: {status.min_pairs}/{job.pairs} pairs per anchor{rating}")
            rounds = gauntlet_chunk_rounds(self.c.chunk_rounds, len(anchors), remaining=job.pairs - status.min_pairs)
            code = self.chunk(
                job.id,
                lambda chunk, index, rounds=rounds: gauntlet_fastchess_args(
                    job, engine, anchors, chunk, index, concurrency, book, rounds
                ),
            )
            if code != 0:
                return code
            status = gauntlet_status(job, job_dir, "running")
        self.statuses[job.id] = status
        summary = status.model_dump(mode="json") | {
            "engine": job.engine,
            "options": list(job.options),
            "tc": GAUNTLET_TC.tc,
            "bench": self.c.engines[job.engine].bench,
        }
        rating = "no rating" if status.rating is None else f"rating {status.rating:.0f}"
        self.finish(job.id, summary, rating)
        return 0

    def finish(self, job_id: str, summary: dict[str, Any], verdict_text: str) -> None:
        job_dir = self.root / job_id
        extra = {
            f"{job_id}.json": (json.dumps(summary, indent=2) + "\n").encode("utf-8"),
            f"{job_id}.pgn.gz": _games_gz(job_dir),
        }
        self.publish(f"{self.c.name}: {job_id} {verdict_text}", None, extra)
        (job_dir / "done").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, indent=2))


def run(c: Campaign, cores: int, syzygy: Path | None, push: bool) -> int:
    _keep_awake()
    if campaign_finished(c, CACHE / "campaigns"):
        print(f"campaign {c.name}: every job is done")
        return 0
    verify_files(c)
    runner = _Runner(c, cores, syzygy, push)
    runner.publish(f"{c.name}: start", None)
    _engines_from_branch(c)
    _anchors_from_branch(c)
    for job in c.jobs:
        if (runner.root / job.id / "done").exists():
            continue
        code = runner.sprt(job) if isinstance(job, Job) else runner.gauntlet(job)
        if code != 0:
            return code
    print(f"campaign {c.name} finished")
    return 0


def status_line(job: Job | GauntletJob, job_dir: Path) -> str:
    """One `status` line. Only the runner's `done` file makes a job done: the verdict is taken at the end of a
    chunk, so a tally that crosses a bound inside a chunk still being played is shown as provisional (`H1?`)."""
    finished = (job_dir / "done").exists()
    state: Literal["pending", "running", "done"] = (
        "done" if finished else "running" if chunk_dirs(job_dir) else "pending"
    )
    s = any_status(job, job_dir, state)
    if isinstance(s, JobStatus):
        verdict = "" if s.verdict is None else s.verdict if finished else f"{s.verdict}?"
        elo = "" if s.elo is None else f"  Elo {s.elo:+.1f}"
        return f"{job.id:20} {state:8} {verdict:12} games {s.games:6}  LLR {s.llr:+.2f}{elo}"
    rating = "" if s.rating is None else f"  rating {s.rating:.0f}"
    return f"{job.id:20} {state:8} {'gauntlet':12} games {s.games:6}  pairs/anchor {s.min_pairs}{rating}"


def print_status(c: Campaign) -> None:
    root = CACHE / "campaigns" / c.name
    for j in c.jobs:
        print(status_line(j, root / j.id))


# --------------------------------------------------------------------------------------------- preparing


UCI_TIMEOUT_S = 30
_BOT_SWITCHES = ("botmode", "uci_limitstrength")


def uci_option_defaults(binary: Path) -> dict[str, str]:
    """Option name -> its declared default, from the engine's answer to `uci` (options without one are left out)."""
    proc = subprocess.run(
        [str(binary)], input="uci\nquit\n", capture_output=True, text=True, timeout=UCI_TIMEOUT_S, check=False
    )
    out: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if not line.startswith("option name "):
            continue
        name, _, rest = line[len("option name ") :].partition(" type ")
        _, found, value = rest.partition(" default ")
        if found:
            out[name] = re.split(r" (?:min|max|var) ", value, maxsplit=1)[0]
    if not out:
        raise RuntimeError(f"{binary} declared no options:\n{proc.stdout}")
    return out


def _bot_options(options: Sequence[str]) -> tuple[bool, str | None]:
    """Whether `options` turn bot mode on, and the `Temperature` they set (None: the engine's default)."""
    values = {k.strip().lower(): v.strip() for k, _, v in (o.partition("=") for o in options)}
    bot = any(values.get(switch, "").lower() == "true" for switch in _BOT_SWITCHES)
    return bot, values.get("temperature")


def check_bot_temperatures(
    jobs: Sequence[dict[str, Any]], binaries: dict[str, Path], engine_options: Callable[[Path], dict[str, str]]
) -> None:
    """Refuses a job whose bot plays the best move at every rating (`Temperature` 0, ARCHITECTURE §9.6)."""
    probed: dict[Path, dict[str, str]] = {}

    def defaults(path: Path) -> dict[str, str]:
        if path not in probed:
            probed[path] = engine_options(path)
        return probed[path]

    for job in jobs:
        runs = (
            [(job["engine"], job.get("options", ()))]
            if job.get("kind") == "gauntlet"
            else [(job["base"], job.get("base_options", ())), (job["dev"], job.get("dev_options", ()))]
        )
        for sha, options in runs:
            bot, temperature = _bot_options(options)
            if not bot:
                continue
            if temperature is None:
                temperature = defaults(binaries[sha]).get("Temperature", "0")
            if float(temperature) == 0:
                raise ValueError(
                    f"job {job['id']}: bot mode with Temperature 0 plays the best move at every TargetElo; "
                    "set Temperature (e.g. Temperature=10) or use an engine whose default is not 0"
                )


def prepare_campaign(
    draft: dict[str, Any],
    *,
    resolve: Callable[[str], str],
    build: Callable[[str, int | None], BuiltEngine],
    engine_options: Callable[[Path], dict[str, str]] = uci_option_defaults,
) -> tuple[Campaign, dict[str, Path]]:
    """A campaign from a draft that names commits by ref (ARCHITECTURE §9.6); every commit is built once."""
    if "engines" in draft:
        raise ValueError("a draft lists no 'engines': they are built from the refs of its jobs")
    benches: dict[str, int] = draft.get("benches", {})
    jobs: list[dict[str, Any]] = []
    refs: dict[str, str] = {}  # sha -> first ref naming it
    for job in draft["jobs"]:
        keys = ("engine",) if job.get("kind") == "gauntlet" else ("base", "dev")
        resolved = dict(job)
        for key in keys:
            sha = resolve(job[key])
            resolved[key] = sha
            refs.setdefault(sha, job[key])
        jobs.append(resolved)
    engines: dict[str, EngineSpec] = {}
    binaries: dict[str, Path] = {}
    for sha, ref in refs.items():
        bench = benches.get(ref)
        built = build(sha, bench)
        engines[sha] = EngineSpec(bench=built.bench, win32_sha256=hashlib.sha256(built.path.read_bytes()).hexdigest())
        binaries[sha] = built.path
    check_bot_temperatures(jobs, binaries, engine_options)
    doc = {k: v for k, v in draft.items() if k != "benches"} | {"jobs": jobs, "engines": engines}
    doc.setdefault("engines_branch", "sprt-engines")
    doc.setdefault("results_branch", "sprt-results")
    return Campaign.model_validate(doc), binaries


def commit_engines(
    binaries: dict[str, Path], branch: str, repo: Path, campaign: str, tree: Path | None = None
) -> list[str]:
    """Commits the binaries that `branch` does not hold yet (a temporary worktree); returns the added names."""
    held = set(_git(repo, "ls-tree", "--name-only", branch).split())
    names = {sha: f"regence-{sha[:12]}.exe" for sha in binaries}
    missing = sorted((names[sha], path) for sha, path in binaries.items() if names[sha] not in held)
    if not missing:
        return []
    tree = tree or CACHE / "engines-worktree"
    if tree.exists():
        _git(repo, "worktree", "remove", "--force", str(tree))
    _git(repo, "worktree", "prune")
    _git(repo, "worktree", "add", "-q", str(tree), branch)
    try:
        for name, path in missing:
            shutil.copyfile(path, tree / name)
        _git(tree, "add", *[name for name, _ in missing])
        _git(tree, "commit", "-q", "-m", f"sprt-engines: binaries for campaign {campaign}")
    finally:
        _git(repo, "worktree", "remove", "--force", str(tree))
    return [name for name, _ in missing]


def _prepare(draft_path: Path, push: bool) -> int:
    draft = json.loads(draft_path.read_text(encoding="utf-8"))

    def resolve(ref: str) -> str:
        return _git(REPO_ROOT, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()

    def build(sha: str, bench: int | None) -> BuiltEngine:
        expected = bench if bench is not None else expected_bench(_git(REPO_ROOT, "log", "-1", "--format=%B", sha))
        return build_ref(sha, expected)

    c, binaries = prepare_campaign(draft, resolve=resolve, build=build)
    out = CAMPAIGNS / f"{c.name}.json"
    out.write_text(c.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    load_campaign(out)  # the written file must load like any campaign
    added = commit_engines(binaries, c.engines_branch, REPO_ROOT, c.name)
    print(f"{out}: {len(c.jobs)} jobs, {len(c.engines)} engines; added to {c.engines_branch}: {added or 'nothing'}")
    if push:
        _git(REPO_ROOT, "push", "-q", "origin", c.engines_branch)
        print(f"pushed {c.engines_branch}; commit and push {out.relative_to(REPO_ROOT)} with master")
    return 0


# --------------------------------------------------------------------------------------------- published results


def results_table(docs: dict[str, dict[str, Any]]) -> list[str]:
    """One header per campaign and one line per job, from the published status.json files."""
    if not docs:
        return ["no campaign results published yet"]
    out: list[str] = []
    for name in sorted(docs):
        doc = docs[name]
        running = f", running {doc['running']}" if doc.get("running") else ""
        out.append(f"== {name} (updated {doc.get('updated', '?')}{running})")
        for job in doc.get("jobs", []):
            state = job.get("verdict") or job.get("state", "?")
            if job.get("kind") == "gauntlet":
                rating = "" if job.get("rating") is None else f"  rating {job['rating']:.0f}"
                interval = "" if job.get("rating_95") is None else " [{:.0f}, {:.0f}]".format(*job["rating_95"])
                out.append(f"  {job['id']:20} {state:12} games {job.get('games', 0):6}  "
                           f"{job.get('min_pairs', 0)} pairs/anchor{rating}{interval}")  # fmt: skip
            else:
                elo = "" if job.get("elo") is None else f"  Elo {job['elo']:+.1f}"
                interval = "" if job.get("elo_95") is None else " [{:+.1f}, {:+.1f}]".format(*job["elo_95"])
                out.append(f"  {job['id']:20} {state:12} games {job.get('games', 0):6}  "
                           f"LLR {job.get('llr', 0.0):+.2f}{elo}{interval}")  # fmt: skip
    return out


MINUS = chr(0x2212)  # typographic minus sign of the Markdown reports
SIGMA = chr(0x3C3)  # Greek small sigma


def _signed(x: float, digits: int = 1) -> str:
    text = f"{abs(x):.{digits}f}"
    return ("+" if x >= 0 else MINUS) + text


def _job_spec(campaign_name: str, job_id: str) -> dict[str, Any] | None:
    """The job as written in tools/campaigns/<name>.json, when this clone has the file."""
    path = CAMPAIGNS / f"{campaign_name}.json"
    if not path.is_file():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    return next((j for j in doc.get("jobs", []) if j.get("id") == job_id), None)


def verdict_markdown(campaign_name: str, job: dict[str, Any], spec: dict[str, Any] | None = None) -> str:
    """A pull-request comment with the published result of one job: verdict, games, Elo, LOS, LLR or the rating."""
    state = job.get("verdict") or job.get("state", "?")
    lines = [f"### Campaign `{campaign_name}`, job `{job['id']}`: **{state}**", "", job.get("title", ""), ""]
    if spec:
        if job.get("kind") == "gauntlet":
            lines += [f"Engine `{str(spec.get('engine', '?'))[:12]}` against {', '.join(spec.get('anchors', []))}.", ""]
        else:
            lines += [f"dev `{str(spec.get('dev', '?'))[:12]}` vs base `{str(spec.get('base', '?'))[:12]}`, "
                      f"time control {spec.get('tc', 'stc')}.", ""]  # fmt: skip
    if not job.get("games"):
        lines += ["no games yet", ""]
    elif job.get("kind") == "gauntlet":
        if job.get("rating") is not None:
            lo, hi = job["rating_95"]
            sigmas = f"{SIGMA}_stat {job.get('sigma_stat', 0.0):.1f}, {SIGMA}_anchor {job.get('sigma_anchor', 0.0):.1f}"
            lines += [f"**rating {job['rating']:.0f}** (95 %: {lo:.0f} … {hi:.0f}) on the anchors' scale, {sigmas}", ""]
        lines += ["| Anchor | Rating | Games | Score |", "|---|---|---|---|"]
        for name, anchor in job.get("anchors", {}).items():
            games = 2 * sum(anchor.get("pentanomial", []))
            lines.append(f"| {name} | {anchor['rating']:.0f} | {games} | {100 * anchor['score']:.1f} % |")
        if job.get("flagged"):
            lines += ["", f"Outside the informative range [10 %, 90 %]: {', '.join(job['flagged'])}"]
        lines.append("")
    else:
        p = Pentanomial(tuple(job["pentanomial"]))
        lo_b, hi_b = job["bounds_elo"]
        kind = "non-regression" if hi_b <= 0 else "gainer"
        lines += [
            "| | |",
            "|---|---|",
            f"| Games | {job['games']:,} ({p.pairs:,} pairs) |",
            f"| Pentanomial | {list(p.counts)} |",
        ]
        if job.get("elo") is not None and job.get("elo_95") is not None:
            lo, hi = job["elo_95"]
            lines.append(f"| Elo | {_signed(job['elo'])} (95 %: {_signed(lo)} … {_signed(hi)}) |")
        lines += [
            f"| LOS | {100 * los(p):.1f} % |",
            f"| LLR | {_signed(job.get('llr', 0.0), 2)} (bounds {_signed(job['llr_bounds'][0], 2)} … "
            f"{_signed(job['llr_bounds'][1], 2)}) |",
            f"| SPRT bounds | [{_signed(lo_b)}, {_signed(hi_b)}] Elo ({kind}) |",
            "",
        ]
    command = f"uv run python -m tools.campaign verdict --campaign {campaign_name} --job {job['id']}"
    lines.append(f"Published on branch `sprt-results` by `tools.campaign`; regenerate with `{command}`.")
    return "\n".join(lines) + "\n"


def history_markdown(docs: dict[str, dict[str, Any]], generated: str) -> str:
    """docs/MEASUREMENTS.md: one row per published job, newest campaign first."""
    out = [
        "# Measurement history",
        "",
        "Every SPRT and gauntlet published on the branch `sprt-results`, generated by "
        f"`uv run python -m tools.campaign history` on {generated}. Do not edit by hand: regenerate it. Decisions and "
        "context for each result are in TODO.md.",
        "",
    ]
    if not docs:
        return "\n".join([*out, "no campaign results published yet", ""])
    out += ["| Campaign | Job | Result | Games | Elo (95 %) or rating | Title |", "|---|---|---|---|---|---|"]
    for name in sorted(docs, reverse=True):
        for job in docs[name].get("jobs", []):
            state = job.get("verdict") or job.get("state", "?")
            if job.get("kind") == "gauntlet":
                value = (
                    ""
                    if job.get("rating") is None
                    else "rating {:.0f} ({:.0f} … {:.0f})".format(job["rating"], *job["rating_95"])
                )
            elif job.get("elo") is not None and job.get("elo_95") is not None:
                value = f"{_signed(job['elo'])} ({_signed(job['elo_95'][0])} … {_signed(job['elo_95'][1])})"
            else:
                value = ""
            title = str(job.get("title", "")).replace("|", "/")
            out.append(f"| `{name}` | `{job['id']}` | {state} | {job.get('games', 0):,} | {value} | {title} |")
    return "\n".join([*out, ""])


def post_pr_comment(pr: int, body: str) -> None:
    """Posts `body` as a comment on pull request `pr` with the GitHub CLI (an outward action: only on --post)."""
    # gh reads the body as UTF-8; the console code page (cp1251 on a Russian Windows) has no U+2212 or U+2026.
    proc = subprocess.run(
        ["gh", "pr", "comment", str(pr), "--body-file", "-"],
        input=body,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh pr comment {pr} failed: {proc.stderr.strip()}")


def fetch_results(branch: str = "sprt-results") -> dict[str, dict[str, Any]]:
    """The status.json of every campaign on the results branch (empty when nothing was pushed yet)."""
    if not _git(REPO_ROOT, "ls-remote", "--heads", "origin", branch).strip():
        return {}
    ref = f"refs/remotes/origin/{branch}"
    _git(REPO_ROOT, "fetch", "-q", "origin", f"+refs/heads/{branch}:{ref}")
    docs: dict[str, dict[str, Any]] = {}
    for path in _git(REPO_ROOT, "ls-tree", "-r", "--name-only", ref).split():
        if path.endswith("/status.json"):
            docs[path.split("/")[0]] = json.loads(_git(REPO_ROOT, "show", f"{ref}:{path}"))
    return docs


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
    sub.add_parser("results", help="fetch the results branch and summarise every published campaign")
    v = sub.add_parser("verdict", help="the published result of one job as a pull-request comment (Markdown)")
    v.add_argument("--campaign", required=True)
    v.add_argument("--job", required=True)
    v.add_argument("--pr", type=int, help="pull request the comment belongs to")
    v.add_argument("--post", action="store_true", help="post it on --pr with the GitHub CLI (gh)")
    h = sub.add_parser("history", help="docs/MEASUREMENTS.md: every published job in one table")
    h.add_argument("-o", "--output", type=Path, help="write here instead of printing")
    pr = sub.add_parser("prepare", help="build the engines of a draft and write the campaign file")
    pr.add_argument("draft", type=Path)
    pr.add_argument("--push", action="store_true", help="also push the engines branch")
    args = parser.parse_args(argv)
    if args.command == "results":
        print("\n".join(results_table(fetch_results())))
        return 0
    if args.command in ("verdict", "history") and isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # the reports use a minus sign and an ellipsis, which cp1252 lacks
    if args.command == "verdict":
        if args.post and args.pr is None:
            print("verdict: --post needs --pr", file=sys.stderr)
            return 2
        doc = fetch_results().get(args.campaign)
        job = next((j for j in (doc or {}).get("jobs", []) if j.get("id") == args.job), None)
        if job is None:
            print(f"verdict: no job {args.job} in published campaign {args.campaign}", file=sys.stderr)
            return 2
        body = verdict_markdown(args.campaign, job, _job_spec(args.campaign, args.job))
        print(body)
        if args.post:
            post_pr_comment(args.pr, body)
        return 0
    if args.command == "history":
        text = history_markdown(fetch_results(), time.strftime("%Y-%m-%d"))
        if args.output:
            args.output.write_text(text, encoding="utf-8", newline="\n")
        else:
            print(text)
        return 0
    if args.command == "prepare":
        try:
            return _prepare(args.draft, args.push)
        except BenchGuardError as e:
            print(f"bench guard: {e}", file=sys.stderr)
            return 2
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
