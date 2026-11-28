"""Accuracy of the tactical-motif detector against Lichess puzzle themes (M16, ARCHITECTURE §11.4).

    uv run python -m tools.motifbench build [--puzzles URL|FILE] [--count 3000]   # tests/data/motif_puzzles.json
    uv run python -m tools.motifbench run [--write-baseline FILE]                  # recall and precision per motif
    uv run python -m tools.motifbench run --analyze-depth 10 [--jobs 4]           # the same through analyze_move

`run` sends every puzzle's position and its whole solution line (the opponent's move that allowed the tactic, then
the solution) to the engine's `motifs` command and counts, per motif, the puzzles where the solver's side shows the
motif and the puzzles Lichess tagged with the matching theme. One engine process, no search: a few seconds.

With `--analyze-depth` the engine finds the line itself, as when coaching a game: `analyze_move` of the opponent's
move at that depth, then (a) the motifs the solver's side makes in the played line and (b) the motifs the coach
names for it (`tactics` of kind threat or allowed; a forced mate against the mover counts as `mate`). This depends
on the search, so it has no baseline; the numbers are recorded in TODO.md (M16).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from regence_sdk import CoachInterpreter, EngineClient
from regence_sdk.engine_client import find_engine_binary
from regence_sdk.schemas import AnalyzeMoveResult, MotifsResult
from tools.coachbench import (
    MAX_RATING,
    MIN_PLAYS,
    MIN_POPULARITY,
    MIN_RATING,
    PUZZLE_URL,
    open_puzzles,
    parse_puzzle,
    run_pool,
)

ROOT = Path(__file__).resolve().parent.parent
PUZZLES = ROOT / "tests" / "data" / "motif_puzzles.json"
BASELINE = ROOT / "tests" / "data" / "motifbench_baseline.json"
DEFAULT_COUNT = 3000

# Lichess theme -> motif (§6.7). `mate` covers mateIn1 … mateIn5, which Lichess always tags with `mate` too.
THEMES: dict[str, str] = {
    "hangingPiece": "hanging_piece",
    "fork": "fork",
    "pin": "pin",
    "skewer": "skewer",
    "discoveredAttack": "discovered_attack",
    "discoveredCheck": "discovered_check",
    "doubleCheck": "double_check",
    "capturingDefender": "removal_of_defender",
    "deflection": "deflection",
    "attraction": "attraction",
    "trappedPiece": "trapped_piece",
    "mate": "mate",
    "backRankMate": "back_rank_mate",
    "smotheredMate": "smothered_mate",
    "intermezzo": "intermezzo",
    "xRayAttack": "x_ray",
}
# Motifs without a Lichess theme of their own, measured against the themes Lichess gives them instead.
PROXY_THEMES: dict[str, tuple[str, ...]] = {"overloaded_defender": ("deflection", "attraction")}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MotifPuzzle(_Model):
    id: str
    fen: str
    moves: list[str]  # the opponent's move, then the solution (UCI)
    themes: list[str]
    rating: int


class MotifPuzzleSet(_Model):
    version: int
    created: str
    source: str
    last_modified: str
    filter: str
    puzzles: list[MotifPuzzle]


class MotifScore(_Model):
    motif: str
    theme: str
    tagged: int  # puzzles with the theme
    found: int  # puzzles where the solver's side shows the motif
    both: int

    @property
    def recall(self) -> float | None:
        return 100.0 * self.both / self.tagged if self.tagged else None

    @property
    def precision(self) -> float | None:
        return 100.0 * self.both / self.found if self.found else None


class MotifBench(_Model):
    puzzles: int
    scores: list[MotifScore]


def keep(rating: int, popularity: int, plays: int) -> bool:
    """The puzzle filter of the coaching golden set (§11.1)."""
    return MIN_RATING <= rating <= MAX_RATING and popularity >= MIN_POPULARITY and plays >= MIN_PLAYS


def select(rows: Iterable[dict[str, str]], count: int) -> list[MotifPuzzle]:
    """The first `count` puzzles of the file that pass the filter, with all their themes."""
    out: list[MotifPuzzle] = []
    for row in rows:
        p = parse_puzzle(row)
        if not keep(p.rating, p.popularity, p.plays):
            continue
        out.append(MotifPuzzle(id=p.id, fen=p.fen, moves=row["Moves"].split(), themes=list(p.themes), rating=p.rating))
        if len(out) >= count:
            break
    return out


def solver_motifs(result: MotifsResult) -> set[str]:
    """Motifs of the solver's moves (odd plies: ply 0 is the opponent's move that allowed the tactic)."""
    return {m.motif for m in result.motifs if m.ply % 2 == 1}


def score(puzzles: Sequence[MotifPuzzle], found: Sequence[set[str]]) -> MotifBench:
    scores = []
    pairs = [(motif, (theme,)) for theme, motif in THEMES.items()] + list(PROXY_THEMES.items())
    for motif, themes in pairs:
        theme = "+".join(themes)
        tagged = [any(t in p.themes for t in themes) for p in puzzles]
        shown = [motif in f for f in found]
        scores.append(
            MotifScore(
                motif=motif,
                theme=theme,
                tagged=sum(tagged),
                found=sum(shown),
                both=sum(t and s for t, s in zip(tagged, shown, strict=True)),
            )
        )
    return MotifBench(puzzles=len(puzzles), scores=scores)


def run_engine(puzzles: Sequence[MotifPuzzle], engine: Path) -> list[MotifsResult]:
    """`motifs` on every puzzle line, all in one engine process (the command answers at once, no search)."""
    commands = []
    for p in puzzles:
        commands += [f"position fen {p.fen}", "motifs moves " + " ".join(p.moves)]
    commands.append("quit")
    out = subprocess.run(
        [str(engine)], input="\n".join(commands) + "\n", capture_output=True, text=True, check=True, timeout=600
    ).stdout
    results = [
        MotifsResult.model_validate_json(line[len("motifs ") :])
        for line in out.splitlines()
        if line.startswith("motifs ")
    ]
    if len(results) != len(puzzles):
        raise RuntimeError(f"expected {len(puzzles)} motifs replies, got {len(results)}")
    return results


def analysis_motifs(raw: AnalyzeMoveResult) -> set[str]:
    """Motifs the solver's side (the opponent of the move judged) makes in the played line of an analysis."""
    if raw.motifs is None:
        return set()
    return {m.motif for m in raw.motifs.played if m.side != raw.side_to_move}


def coach_motifs(raw: AnalyzeMoveResult) -> set[str]:
    """Motifs the coach names for the move: threats and allowed tactics; a forced mate against the mover."""
    e = CoachInterpreter().interpret(raw)
    named: set[str] = {t.motif for t in e.tactics if t.kind in ("threat", "allowed") and t.motif is not None}
    if raw.played.mate is not None and raw.played.mate < 0:
        named.add("mate")
    return named


async def analyze_all(puzzles: Sequence[MotifPuzzle], depth: int, jobs: int, engine: Path) -> list[AnalyzeMoveResult]:
    """`analyze_move` of each puzzle's first move (the mistake), after `ucinewgame`, over `jobs` engines."""

    async def work(client: EngineClient, p: MotifPuzzle) -> AnalyzeMoveResult:
        await client.new_game()
        return await client.analyze_move(p.moves[0], p.fen, depth=depth, multipv=1)

    return await run_pool(puzzles, work, jobs=jobs, engine=engine, hash_mb=16, label="analyze_move")


def _cell(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} %"


def table(bench: MotifBench, source: str = "solution lines") -> str:
    lines = [
        f"Motifs on {bench.puzzles:,} Lichess puzzles ({source}):",
        "",
        "| Motif | Lichess theme | Tagged | Found | Recall | Precision |",
        "|---|---|---|---|---|---|",
    ]
    for s in bench.scores:
        lines.append(
            f"| `{s.motif}` | `{s.theme}` | {s.tagged} | {s.found} | {_cell(s.recall)} | {_cell(s.precision)} |"
        )
    return "\n".join(lines)


def read_set(path: Path) -> MotifPuzzleSet:
    return MotifPuzzleSet.model_validate_json(path.read_text(encoding="utf-8"))


def write_json(path: Path, model: BaseModel) -> None:
    path.write_text(model.model_dump_json(indent=1) + "\n", encoding="utf-8", newline="\n")


def write_set(path: Path, puzzle_set: MotifPuzzleSet) -> None:
    """The set with one compact puzzle per line (a third of the indented size, still readable in a diff)."""
    head = puzzle_set.model_dump(exclude={"puzzles"})
    lines = ["{"] + [f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}," for k, v in head.items()]
    lines.append('  "puzzles": [')
    rows = [json.dumps(p.model_dump(), ensure_ascii=False, separators=(",", ":")) for p in puzzle_set.puzzles]
    lines += [f"    {row}," for row in rows[:-1]] + ([f"    {rows[-1]}"] if rows else [])
    lines += ["  ]", "}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="tools.motifbench", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="select the puzzle set from the Lichess puzzle database")
    b.add_argument("--puzzles", default=PUZZLE_URL, help="lichess_db_puzzle.csv(.zst), URL or file")
    b.add_argument("--count", type=int, default=DEFAULT_COUNT)
    b.add_argument("-o", "--out", type=Path, default=PUZZLES)
    r = sub.add_parser("run", help="recall and precision per motif")
    r.add_argument("--set", type=Path, default=PUZZLES)
    r.add_argument("--engine", type=Path, default=None)
    r.add_argument("--write-baseline", type=Path, default=None)
    r.add_argument("--analyze-depth", type=int, default=None, help="find the lines with analyze_move at this depth")
    r.add_argument("--jobs", type=int, default=4, help="engine processes for --analyze-depth")
    args = parser.parse_args(argv)

    if args.command == "build":
        with open_puzzles(args.puzzles) as (rows, modified):
            puzzles = select(rows, args.count)
        write_set(
            args.out,
            MotifPuzzleSet(
                version=1,
                created=datetime.date.today().isoformat(),
                source=args.puzzles,
                last_modified=modified,
                filter=f"rating {MIN_RATING}-{MAX_RATING}, popularity >= {MIN_POPULARITY}, plays >= {MIN_PLAYS}, "
                "file order",
                puzzles=puzzles,
            ),
        )
        print(f"{len(puzzles)} puzzles -> {args.out}")
        return 0

    puzzle_set = read_set(args.set)
    engine = args.engine or find_engine_binary()
    if args.analyze_depth is not None:
        raws = asyncio.run(analyze_all(puzzle_set.puzzles, args.analyze_depth, args.jobs, engine))
        depth = f"analyze_move depth {args.analyze_depth}"
        print(table(score(puzzle_set.puzzles, [analysis_motifs(r) for r in raws]), f"{depth}, played line"))
        print()
        print(table(score(puzzle_set.puzzles, [coach_motifs(r) for r in raws]), f"{depth}, named by the coach"))
        return 0
    results = run_engine(puzzle_set.puzzles, engine)
    bench = score(puzzle_set.puzzles, [solver_motifs(x) for x in results])
    print(table(bench))
    if args.write_baseline:
        write_json(args.write_baseline, bench)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
