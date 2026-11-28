"""Coaching quality (ARCHITECTURE §11): a golden set of judged moves and three metrics, like `bench` for the coach.

    uv run python -m tools.coachbench run                       # Explain: stability S %, faithfulness F %, ...
    uv run python -m tools.coachbench run --check tests/data/coachbench_baseline.json
    uv run python -m tools.coachbench run --write-baseline tests/data/coachbench_baseline.json
    uv run python -m tools.coachbench compare a.json b.json     # two builds: same verdict and cause?
    uv run python -m tools.coachbench build --games .cache/humanlike/positions4000.jsonl

Every analysis starts with `ucinewgame`, so the results do not depend on the order of the positions or on the
number of engine processes (`--jobs`).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import datetime
import hashlib
import io
import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import zstandard
from pydantic import BaseModel, ConfigDict

from regence_sdk import CoachInterpreter, EngineClient
from regence_sdk.coach_interpreter import COACH_DEPTH as SDK_COACH_DEPTH
from regence_sdk.engine_client import find_engine_binary
from regence_sdk.schemas import MoveClassification, MoveExplanation
from tools.humanlike import HumanMove, read_positions

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "data" / "coach_golden.json"
BASELINE = ROOT / "tests" / "data" / "coachbench_baseline.json"
PUZZLE_URL = "https://database.lichess.org/lichess_db_puzzle.csv.zst"

DEPTHS = (12, 14, 16)  # stability over these; the coach's default first (ARCHITECTURE §11.2)
COACH_DEPTH = SDK_COACH_DEPTH
MULTIPV = 3
HASH_MB = 16
REFERENCE_DEPTH = 20
REFERENCE_HASH_MB = 64
REFERENCE_MOVETIME_MS = 60_000  # cap per search: a few check-heavy positions need minutes for depth 20
MIN_REFERENCE_DEPTH = 16
PREFILTER_DEPTH = 12
TOLERANCE = 2.0
FAITHFUL_SHARE = 0.5

DEFAULT_THEMES = (
    "hangingPiece",
    "fork",
    "pin",
    "skewer",
    "discoveredAttack",
    "deflection",
    "attraction",
    "trappedPiece",
    "backRankMate",
    "mateIn1",
    "mateIn2",
    "doubleCheck",
)
PER_THEME = 25
MIN_RATING, MAX_RATING = 800, 2400
MIN_POPULARITY, MIN_PLAYS = 50, 100
GAME_MISTAKES, GAME_GOOD = 150, 50

# The judged positions of tests/test_coach_explanations.py.
FIXTURES = (
    ("fixture-scandinavian-qe4", "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3", "d5e4"),
    ("fixture-scholar-d3", "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", "d2d3"),
    ("fixture-scholar-qxf7", "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", "h5f7"),
    ("fixture-back-rank-h3", "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "h2h3"),
    ("fixture-quiet-bd3", "r2q1rk1/pp1nbppp/2p1p3/3pPb2/3P4/2P2N2/PP2BPPP/R1BQ1RK1 w - - 0 9", "e2d3"),
    ("fixture-recapture-bxc3", "6k1/pp3ppp/4pn2/8/8/2b1PN2/PP1B1PPP/6K1 w - - 0 1", "b2c3"),
    ("fixture-long-diagonal-g4", "r4rk1/pb2qppp/1p2pn2/2p5/2PP4/P1QBP3/5PPP/R4RK1 w - - 0 15", "g2g4"),
)

Verdict = Literal["blunder", "mistake", "inaccuracy", "good"]
Source = Literal["puzzle", "fixture", "game"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Reference(_Model):
    depth: int
    classification: MoveClassification
    verdict: Verdict
    cause: str
    motif: Literal["tactical", "positional", "none"]
    delta_cp: int
    best_move: str


class GoldenPosition(_Model):
    id: str
    source: Source
    fen: str
    move: str
    themes: list[str]
    rating: int | None
    reference: Reference


class GoldenSet(_Model):
    version: int
    created: str
    engine: str
    sources: dict[str, str]
    positions: list[GoldenPosition]


class DepthResult(_Model):
    classification: MoveClassification
    verdict: Verdict
    cause: str
    delta_cp: int
    cause_cp: int | None  # delta_trace value of the cause when it is a domain
    mate: bool  # a mate in the best or the played line


class Metrics(_Model):
    stability: float
    faithfulness: float
    agreement: float
    positions: int
    faithfulness_positions: int


class Results(_Model):
    golden_sha256: str
    depths: list[int]
    coach_depth: int
    multipv: int
    hash_mb: int
    engine: str
    metrics: Metrics
    positions: dict[str, dict[str, DepthResult]]  # id -> depth -> result


# --------------------------------------------------------------------------- verdicts and metrics
_VERDICTS: dict[MoveClassification, Verdict] = {
    MoveClassification.BLUNDER: "blunder",
    MoveClassification.MISTAKE: "mistake",
    MoveClassification.INACCURACY: "inaccuracy",
}


def verdict_of(cls: MoveClassification) -> Verdict:
    return _VERDICTS.get(cls, "good")


def main_cause(e: MoveExplanation) -> str:
    if verdict_of(e.classification) == "good" or not e.insights:
        return "none"
    return e.insights[0].term


def depth_result(e: MoveExplanation) -> DepthResult:
    cause = main_cause(e)
    return DepthResult(
        classification=e.classification,
        verdict=verdict_of(e.classification),
        cause=cause,
        delta_cp=e.delta_cp,
        cause_cp=e.term_deltas.get(cause),
        mate=e.best_mate is not None or e.played_mate is not None,
    )


def faithful(r: DepthResult) -> bool | None:
    """None when faithfulness does not apply (§11.2)."""
    if r.verdict == "good" or r.mate or r.cause_cp is None:
        return None
    return -r.cause_cp >= FAITHFUL_SHARE * r.delta_cp


def _key(r: DepthResult) -> tuple[str, str]:
    return r.verdict, r.cause


def _percent(n: int, d: int) -> float:
    return round(100.0 * n / d, 1) if d else 0.0


def compute_metrics(golden: GoldenSet, results: dict[str, dict[str, DepthResult]]) -> Metrics:
    ids = [p.id for p in golden.positions]
    stable = sum(1 for i in ids if len({_key(results[i][str(d)]) for d in DEPTHS}) == 1)
    judged = [f for i in ids if (f := faithful(results[i][str(COACH_DEPTH)])) is not None]
    agree = sum(1 for p in golden.positions if results[p.id][str(COACH_DEPTH)].verdict == p.reference.verdict)
    return Metrics(
        stability=_percent(stable, len(ids)),
        faithfulness=_percent(sum(judged), len(judged)),
        agreement=_percent(agree, len(ids)),
        positions=len(ids),
        faithfulness_positions=len(judged),
    )


def explain_line(m: Metrics) -> str:
    return (
        f"Explain: stability {m.stability:.1f} %, faithfulness {m.faithfulness:.1f} %, "
        f"agreement {m.agreement:.1f} % ({m.positions} positions)"
    )


def changed_positions(a: Results, b: Results, depth: int = COACH_DEPTH) -> list[str]:
    """Positions whose verdict or cause at `depth` differ between two result sets."""
    d = str(depth)
    return sorted(
        i for i in a.positions.keys() & b.positions.keys() if _key(a.positions[i][d]) != _key(b.positions[i][d])
    )


def agreement_between(a: Results, b: Results) -> float:
    common = a.positions.keys() & b.positions.keys()
    return _percent(len(common) - len(changed_positions(a, b)), len(common))


CI_EVERY = 5  # the CI subset: every fixture and every fifth puzzle and game position (§11.3)
SUBSETS = ("ci",)


def ci_subset(golden: GoldenSet) -> GoldenSet:
    """Every fixture and every CI_EVERY-th position of the other sources, in file order."""
    seen: dict[str, int] = {}
    keep = []
    for p in golden.positions:
        n = seen.get(p.source, 0)
        seen[p.source] = n + 1
        if p.source == "fixture" or n % CI_EVERY == 0:
            keep.append(p)
    return golden.model_copy(update={"positions": keep})


def restrict(results: Results, golden: GoldenSet) -> Results:
    """The results of the positions of `golden` only, with their metrics (a subset of the baseline)."""
    ids = {p.id for p in golden.positions}
    positions = {i: r for i, r in results.positions.items() if i in ids}
    return results.model_copy(update={"positions": positions, "metrics": compute_metrics(golden, positions)})


def check(results: Results, baseline: Results, tolerance: float = TOLERANCE) -> list[str]:
    """Problems that fail the gate (§11.3); empty when the results pass."""
    if results.golden_sha256 != baseline.golden_sha256:
        return ["the golden set differs from the one the baseline was measured on; re-measure the baseline"]
    problems = []
    for name in ("stability", "faithfulness", "agreement"):
        now, base = getattr(results.metrics, name), getattr(baseline.metrics, name)
        if now < base - tolerance:
            problems.append(f"{name} {now:.1f} % is more than {tolerance:.1f} points below the baseline {base:.1f} %")
    return problems


def golden_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def read_golden(path: Path) -> GoldenSet:
    return GoldenSet.model_validate_json(path.read_text(encoding="utf-8"))


def write_json(path: Path, model: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(model.model_dump_json(indent=1) + "\n", encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------- puzzles
@dataclass(frozen=True)
class Puzzle:
    id: str
    fen: str
    move: str  # the first move of `Moves`: the player's move that allowed the tactic
    rating: int
    popularity: int
    plays: int
    themes: tuple[str, ...]


def parse_puzzle(row: dict[str, str]) -> Puzzle:
    return Puzzle(
        id=row["PuzzleId"],
        fen=row["FEN"],
        move=row["Moves"].split()[0],
        rating=int(row["Rating"]),
        popularity=int(row["Popularity"]),
        plays=int(row["NbPlays"]),
        themes=tuple(row["Themes"].split()),
    )


def select_puzzles(
    rows: Iterable[dict[str, str]],
    themes: Sequence[str] = DEFAULT_THEMES,
    per_theme: int = PER_THEME,
) -> list[tuple[Puzzle, str]]:
    """Puzzles in file order, each counted for its listed theme with the fewest picks so far (§11.1)."""
    counts = dict.fromkeys(themes, 0)
    picked: list[tuple[Puzzle, str]] = []
    for row in rows:
        p = parse_puzzle(row)
        if not (MIN_RATING <= p.rating <= MAX_RATING and p.popularity >= MIN_POPULARITY and p.plays >= MIN_PLAYS):
            continue
        open_themes = [t for t in themes if t in p.themes and counts[t] < per_theme]
        if not open_themes:
            continue
        theme = min(open_themes, key=lambda t: (counts[t], themes.index(t)))
        counts[theme] += 1
        picked.append((p, theme))
        if all(c >= per_theme for c in counts.values()):
            break
    return picked


@contextlib.contextmanager
def open_puzzles(source: str) -> Iterator[tuple[Iterator[dict[str, str]], str]]:
    """CSV rows of the puzzle database (URL or file, .csv or .csv.zst) and its `Last-Modified` (or file mtime)."""
    with contextlib.ExitStack() as stack:
        if source.startswith(("http://", "https://")):
            request = urllib.request.Request(source, headers={"User-Agent": "regence-coachbench"})
            response = stack.enter_context(urllib.request.urlopen(request, timeout=60))
            modified = response.headers.get("Last-Modified", "unknown")
            raw = response
        else:
            modified = datetime.datetime.fromtimestamp(Path(source).stat().st_mtime, datetime.UTC).isoformat()
            raw = stack.enter_context(Path(source).open("rb"))
        stream = (
            stack.enter_context(zstandard.ZstdDecompressor().stream_reader(raw)) if source.endswith(".zst") else raw
        )
        text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
        yield iter(csv.DictReader(text)), modified


# --------------------------------------------------------------------------- engine work
async def explain(
    client: EngineClient, fen: str, move: str, depth: int, movetime_ms: int | None = None
) -> MoveExplanation:
    await client.new_game()
    raw = await client.analyze_move(move, fen, depth=depth, movetime=movetime_ms, multipv=MULTIPV)
    return CoachInterpreter().interpret(raw)


async def run_pool[T, R](
    items: Sequence[T],
    work: Callable[[EngineClient, T], Awaitable[R]],
    *,
    jobs: int,
    engine: Path,
    hash_mb: int,
    label: str = "",
) -> list[R]:
    """`work` on every item, spread over `jobs` engine processes; results in item order."""
    results: list[R | None] = [None] * len(items)
    queue: asyncio.Queue[int] = asyncio.Queue()
    for i in range(len(items)):
        queue.put_nowait(i)
    done = 0
    start = time.perf_counter()

    async def worker() -> None:
        nonlocal done
        async with EngineClient(engine, hash_mb=hash_mb, book=False) as client:
            while not queue.empty():
                i = queue.get_nowait()
                results[i] = await work(client, items[i])
                done += 1
                if label and (done % 50 == 0 or done == len(items)):
                    elapsed = time.perf_counter() - start
                    print(f"{label}: {done}/{len(items)} ({elapsed:.0f} s)", file=sys.stderr, flush=True)

    await asyncio.gather(*(worker() for _ in range(max(1, min(jobs, len(items))))))
    assert all(r is not None for r in results)
    return [r for r in results if r is not None]


def _engine_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return out.stdout.strip()


async def measure(golden: GoldenSet, sha256: str, *, jobs: int, engine: Path) -> Results:
    tasks = [(p, d) for p in golden.positions for d in DEPTHS]

    async def work(client: EngineClient, task: tuple[GoldenPosition, int]) -> DepthResult:
        p, d = task
        return depth_result(await explain(client, p.fen, p.move, d))

    flat = await run_pool(tasks, work, jobs=jobs, engine=engine, hash_mb=HASH_MB, label="measure")
    per: dict[str, dict[str, DepthResult]] = {}
    for (p, d), r in zip(tasks, flat, strict=True):
        per.setdefault(p.id, {})[str(d)] = r
    return Results(
        golden_sha256=sha256,
        depths=list(DEPTHS),
        coach_depth=COACH_DEPTH,
        multipv=MULTIPV,
        hash_mb=HASH_MB,
        engine=_engine_commit(),
        metrics=compute_metrics(golden, per),
        positions=per,
    )


def reference_of(e: MoveExplanation) -> Reference:
    return Reference(
        depth=e.depth,  # the depth reached: the reference search may stop at its time cap
        classification=e.classification,
        verdict=verdict_of(e.classification),
        cause=main_cause(e),
        motif=e.motif,
        delta_cp=e.delta_cp,
        best_move=e.best_move,
    )


@dataclass(frozen=True)
class Candidate:
    id: str
    source: Source
    fen: str
    move: str
    themes: tuple[str, ...]
    rating: int | None


@dataclass(frozen=True)
class GameSource:
    name: str
    sha256: str
    moves: list[HumanMove]


def read_games(path: Path) -> GameSource:
    return GameSource(path.name, hashlib.sha256(path.read_bytes()).hexdigest(), read_positions(path))


def is_quiet_positional_mistake(r: Reference) -> bool:
    return r.verdict in ("inaccuracy", "mistake") and r.motif == "positional" and r.cause not in ("none", "mate")


async def build(
    *,
    puzzles: str,
    games: GameSource | None,
    themes: Sequence[str],
    per_theme: int,
    game_mistakes: int,
    game_good: int,
    reference_depth: int,
    jobs: int,
    engine: Path,
) -> GoldenSet:
    with open_puzzles(puzzles) as (rows, modified):
        picked = select_puzzles(rows, themes, per_theme)
    print(f"puzzles: {len(picked)} selected", file=sys.stderr)
    candidates = [Candidate(f"puzzle-{p.id}", "puzzle", p.fen, p.move, (t,), p.rating) for p, t in picked]
    candidates += [Candidate(i, "fixture", fen, move, (), None) for i, fen, move in FIXTURES]

    async def reference(client: EngineClient, c: Candidate) -> Reference:
        return reference_of(await explain(client, c.fen, c.move, reference_depth, REFERENCE_MOVETIME_MS))

    refs = await run_pool(candidates, reference, jobs=jobs, engine=engine, hash_mb=REFERENCE_HASH_MB, label="reference")
    chosen = list(zip(candidates, refs, strict=True))
    sources = {
        "puzzle": f"{puzzles} (Last-Modified {modified}), Lichess puzzle database, CC0",
        "fixture": "tests/test_coach_explanations.py",
    }
    if games is not None:
        chosen += await _game_positions(games, game_mistakes, game_good, reference, jobs, engine)
        sources["game"] = (
            f"{games.name} (sha256 {games.sha256}), human moves of rated games "
            "from the Lichess open database (CC0), sampled by tools.humanlike"
        )
    return GoldenSet(
        version=1,
        created=datetime.date.today().isoformat(),
        engine=_engine_commit(),
        sources=sources,
        positions=[
            GoldenPosition(
                id=c.id, source=c.source, fen=c.fen, move=c.move, themes=list(c.themes), rating=c.rating, reference=r
            )
            for c, r in chosen
        ],
    )


async def _game_positions(
    games: GameSource,
    want_mistakes: int,
    want_good: int,
    reference: Callable[[EngineClient, Candidate], Awaitable[Reference]],
    jobs: int,
    engine: Path,
) -> list[tuple[Candidate, Reference]]:
    seen: set[tuple[str, str]] = set()
    candidates = []
    for n, h in enumerate(games.moves, start=1):
        if (h.fen, h.move) not in seen:
            seen.add((h.fen, h.move))
            candidates.append(Candidate(f"game-{n:04d}", "game", h.fen, h.move, (), h.rating))

    async def prefilter(client: EngineClient, c: Candidate) -> Reference:
        return reference_of(await explain(client, c.fen, c.move, PREFILTER_DEPTH))

    pre = await run_pool(candidates, prefilter, jobs=jobs, engine=engine, hash_mb=HASH_MB, label="prefilter")
    mistakes = [c for c, r in zip(candidates, pre, strict=True) if is_quiet_positional_mistake(r)]
    good = [c for c, r in zip(candidates, pre, strict=True) if r.verdict == "good"]
    print(f"games: {len(mistakes)} mistake and {len(good)} good candidates", file=sys.stderr)

    async def take(
        pool: list[Candidate], want: int, accept: Callable[[Reference], bool]
    ) -> list[tuple[Candidate, Reference]]:
        kept: list[tuple[Candidate, Reference]] = []
        step = max(1, jobs) * 4
        for start in range(0, len(pool), step):
            if len(kept) >= want:
                break
            batch = pool[start : start + step]
            refs = await run_pool(batch, reference, jobs=jobs, engine=engine, hash_mb=REFERENCE_HASH_MB)
            kept += [(c, r) for c, r in zip(batch, refs, strict=True) if accept(r)]
        return kept[:want]

    kept = await take(mistakes, want_mistakes, is_quiet_positional_mistake)
    kept += await take(good, want_good, lambda r: r.verdict == "good")
    return sorted(kept, key=lambda cr: cr[0].id)


# --------------------------------------------------------------------------- command line
def _default_jobs() -> int:
    return max(1, min(4, os.cpu_count() or 1))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="measure the three metrics on the golden set")
    r.add_argument("--golden", type=Path, default=GOLDEN)
    r.add_argument("-o", "--out", type=Path, help="write the per-position results")
    r.add_argument("--check", type=Path, help="fail when a metric drops below this baseline (§11.3)")
    r.add_argument("--tolerance", type=float, default=TOLERANCE)
    r.add_argument("--write-baseline", type=Path, help="write the results as the new baseline")
    r.add_argument("--subset", choices=SUBSETS, help="measure only a subset (ci: about a fifth, §11.3)")
    c = sub.add_parser("compare", help="share of positions with the same depth-10 verdict and cause")
    c.add_argument("a", type=Path)
    c.add_argument("b", type=Path)
    b = sub.add_parser("build", help="build the golden set with reference verdicts (slow: depth 20)")
    b.add_argument("--puzzles", default=PUZZLE_URL, help="lichess_db_puzzle.csv(.zst), URL or file")
    b.add_argument("--games", type=Path, help="tools.humanlike sample file of human moves")
    b.add_argument("--themes", default=",".join(DEFAULT_THEMES))
    b.add_argument("--per-theme", type=int, default=PER_THEME)
    b.add_argument("--game-mistakes", type=int, default=GAME_MISTAKES)
    b.add_argument("--game-good", type=int, default=GAME_GOOD)
    b.add_argument("--reference-depth", type=int, default=REFERENCE_DEPTH)
    b.add_argument("-o", "--out", type=Path, default=GOLDEN)
    for p in (r, b):
        p.add_argument("--jobs", type=int, default=_default_jobs(), help="engine processes (default: up to 4)")
        p.add_argument("--engine", help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    a = parser.parse_args(argv)

    if a.cmd == "compare":
        ra, rb = (Results.model_validate_json(p.read_text(encoding="utf-8")) for p in (a.a, a.b))
        changed = changed_positions(ra, rb)
        print(f"same verdict and cause at depth {COACH_DEPTH}: {agreement_between(ra, rb):.1f} %")
        for i in changed:
            x, y = ra.positions[i][str(COACH_DEPTH)], rb.positions[i][str(COACH_DEPTH)]
            print(f"  {i}: {x.verdict}/{x.cause} -> {y.verdict}/{y.cause}")
        return 0

    if a.cmd == "run" and a.subset is not None and a.write_baseline is not None:
        print("coachbench: a subset cannot be written as the baseline; measure the whole set", file=sys.stderr)
        return 2
    engine = find_engine_binary(a.engine)
    if a.cmd == "build":
        golden = asyncio.run(
            build(
                puzzles=a.puzzles,
                games=read_games(a.games) if a.games else None,
                themes=tuple(a.themes.split(",")),
                per_theme=a.per_theme,
                game_mistakes=a.game_mistakes,
                game_good=a.game_good,
                reference_depth=a.reference_depth,
                jobs=a.jobs,
                engine=engine,
            )
        )
        write_json(a.out, golden)
        counts = {s: sum(1 for p in golden.positions if p.source == s) for s in ("puzzle", "fixture", "game")}
        print(f"{a.out}: {len(golden.positions)} positions {counts}")
        return 0

    golden = read_golden(a.golden)
    if a.subset is not None:
        golden = ci_subset(golden)
    results = asyncio.run(measure(golden, golden_sha256(a.golden), jobs=a.jobs, engine=engine))
    print(explain_line(results.metrics))
    print(f"faithfulness over {results.metrics.faithfulness_positions} positions")
    if a.out:
        write_json(a.out, results)
    if a.write_baseline:
        write_json(a.write_baseline, results)
    if a.check:
        baseline = Results.model_validate_json(a.check.read_text(encoding="utf-8"))
        if a.subset is not None:
            baseline = restrict(baseline, golden)  # the same positions of the full baseline
        problems = check(results, baseline, a.tolerance)
        same_set = results.golden_sha256 == baseline.golden_sha256
        changed = changed_positions(baseline, results) if same_set else []
        if changed:
            print(f"{len(changed)} positions changed verdict or cause at depth {COACH_DEPTH}: {', '.join(changed)}")
        for problem in problems:
            print(f"coachbench: {problem}", file=sys.stderr)
        if problems:
            return 1
        print(f"baseline: {explain_line(baseline.metrics)}; within {a.tolerance:.1f} points")
    return 0


if __name__ == "__main__":
    sys.exit(main())
