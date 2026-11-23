"""Human-likeness of the bot model (ARCHITECTURE §5.7): how often a bot would play the move a human played.

    uv run python -m tools.humanlike sample SOURCE... -o .cache/humanlike/positions.jsonl [--per-band 300]
    uv run python -m tools.humanlike measure .cache/humanlike/positions.jsonl [--elos 800,1200,...] [-o report.json]

Positions come from rated Lichess games (the book's filters, after the book's 16 plies); every position is analysed
once and scored for every target rating, since the bot's search does not depend on its rating.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import random
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from regence_sdk import EngineClient, EngineCommandError, find_engine_binary
from regence_sdk.bot_selector import blunder_cap, boltzmann_probabilities, effective_temperature
from tools.book import (
    DEFAULT_BANDS,
    DEFAULT_MIN_SECONDS,
    accept_game,
    band_index,
    band_label,
    iter_games,
    open_source,
    san_moves,
)

DEFAULT_ELOS: tuple[int, ...] = (800, 1200, 1600, 2000, 2400, 2800)
DEFAULT_MIN_PLY = 16
DEFAULT_MAX_PLY = 80
DEFAULT_PER_GAME = 2
DEFAULT_PER_BAND = 300
DEFAULT_DEPTH = 8
DEFAULT_MULTIPV = 6
DEFAULT_TEMPERATURE = 10.0


class HumanMove(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    fen: str  # position before the move
    move: str  # the move the human played (UCI)
    rating: int  # the mover's rating


def bot_distribution(
    moves: Sequence[str], scores: Sequence[int], complexity: float, elo: int, temperature: float
) -> dict[str, float]:
    """The bot's sampling distribution over candidates `moves` (best first, normalised scores), ARCHITECTURE §5.3."""
    t = effective_temperature(temperature, elo, complexity)
    return dict(zip(moves, boltzmann_probabilities(scores, t, blunder_cap(elo, complexity)), strict=True))


def bot_probability(
    moves: Sequence[str], scores: Sequence[int], complexity: float, human: str, elo: int, temperature: float
) -> float:
    """The bot's probability of playing `human` (0 when it is not a candidate)."""
    return bot_distribution(moves, scores, complexity, elo, temperature).get(human, 0.0)


def brier_score(dist: dict[str, float], human: str) -> float:
    """Brier score over the legal moves: moves outside `dist` have probability 0."""
    return sum(p * p for p in dist.values()) - 2.0 * dist.get(human, 0.0) + 1.0


# --------------------------------------------------------------------------- sampling
@dataclass
class SampleStats:
    games: int = 0
    used: int = 0
    skipped: int = 0  # rejected by the book's filters, or too short
    illegal: int = 0


async def sample_positions(
    client: EngineClient,
    sources: Iterable[Iterable[str]],
    *,
    bands: Sequence[int] = DEFAULT_BANDS,
    per_band: int = DEFAULT_PER_BAND,
    per_game: int = DEFAULT_PER_GAME,
    min_ply: int = DEFAULT_MIN_PLY,
    max_ply: int = DEFAULT_MAX_PLY,
    min_seconds: int = DEFAULT_MIN_SECONDS,
    seed: int = 1,
) -> tuple[list[HumanMove], SampleStats]:
    rng = random.Random(seed)
    stats = SampleStats()
    filled = [0] * len(bands)
    out: list[HumanMove] = []
    for lines in sources:
        for game in iter_games(lines):
            if all(n >= per_band for n in filled):
                return out, stats
            stats.games += 1
            ratings = accept_game(game.tags, min_seconds)
            sans = san_moves(game.movetext, max_ply) if ratings is not None else None
            if ratings is None or sans is None or len(sans) <= min_ply:
                stats.skipped += 1
                continue
            try:
                replay = await client.replay(sans)
            except EngineCommandError:
                stats.illegal += 1
                continue
            stats.used += 1
            fens = [replay.fen, *(p.fen for p in replay.plies)]
            plies = sorted(rng.sample(range(min_ply, len(replay.plies)), min(per_game, len(replay.plies) - min_ply)))
            for ply in plies:
                rating = ratings[0] if fens[ply].split()[1] == "w" else ratings[1]
                band = band_index(rating, bands)
                if filled[band] >= per_band:
                    continue
                filled[band] += 1
                out.append(HumanMove(fen=fens[ply], move=replay.plies[ply].uci, rating=rating))
    return out, stats


def write_positions(path: Path, positions: Iterable[HumanMove]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(p.model_dump_json() + "\n" for p in positions), encoding="utf-8", newline="\n")


def read_positions(path: Path) -> list[HumanMove]:
    return [HumanMove.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# --------------------------------------------------------------------------- measuring
@dataclass
class BandResult:
    band: int  # lower bound
    label: str
    positions: int = 0
    engine: float = 0.0
    coverage: float = 0.0
    bot: dict[int, float] = field(default_factory=dict)  # expected matching rate
    brier: dict[int, float] = field(default_factory=dict)
    best_elo: int | None = None


@dataclass
class Report:
    depth: int
    multipv: int
    temperature: float
    elos: tuple[int, ...]
    bands: list[BandResult]
    skipped_forced: int = 0


async def measure(
    client: EngineClient,
    positions: Sequence[HumanMove],
    *,
    bands: Sequence[int] = DEFAULT_BANDS,
    elos: Sequence[int] = DEFAULT_ELOS,
    depth: int = DEFAULT_DEPTH,
    multipv: int = DEFAULT_MULTIPV,
    temperature: float = DEFAULT_TEMPERATURE,
    progress_every: int = 0,
) -> Report:
    await client.reset_profile()  # the neutral personality
    sums = [
        {"n": 0.0, "engine": 0.0, "coverage": 0.0, **{f"p{e}": 0.0 for e in elos}, **{f"b{e}": 0.0 for e in elos}}
        for _ in bands
    ]
    skipped = 0
    for i, pos in enumerate(positions, 1):
        if progress_every and i % progress_every == 0:
            print(f"{i}/{len(positions)} positions", file=sys.stderr)
        analysis = await client.analyse(pos.fen, depth=depth, multipv=multipv)
        if analysis.complexity.legal_moves <= 1:
            skipped += 1
            continue
        moves = [c.move for c in analysis.candidates]
        scores = [c.normalized_cp for c in analysis.candidates]
        s = sums[band_index(pos.rating, bands)]
        s["n"] += 1
        s["engine"] += moves[0] == pos.move
        s["coverage"] += pos.move in moves
        for e in elos:
            dist = bot_distribution(moves, scores, analysis.complexity.score, e, temperature)
            s[f"p{e}"] += dist.get(pos.move, 0.0)
            s[f"b{e}"] += brier_score(dist, pos.move)
    results: list[BandResult] = []
    for index, (lo, s) in enumerate(zip(bands, sums, strict=True)):
        n = int(s["n"])
        r = BandResult(band=lo, label=band_label(index, bands), positions=n)
        if n:
            r.engine, r.coverage = s["engine"] / n, s["coverage"] / n
            r.bot = {e: s[f"p{e}"] / n for e in elos}
            r.brier = {e: s[f"b{e}"] / n for e in elos}
            r.best_elo = min(sorted(elos), key=lambda e: (r.brier[e], e))
        results.append(r)
    return Report(depth, multipv, temperature, tuple(elos), results, skipped)


def report_json(report: Report) -> dict[str, object]:
    return {
        "depth": report.depth,
        "multipv": report.multipv,
        "temperature": report.temperature,
        "elos": list(report.elos),
        "skipped_forced": report.skipped_forced,
        "bands": [
            {
                "band": b.band,
                "label": b.label,
                "positions": b.positions,
                "engine": b.engine,
                "coverage": b.coverage,
                "bot": {str(e): v for e, v in b.bot.items()},
                "brier": {str(e): v for e, v in b.brier.items()},
                "best_elo": b.best_elo,
            }
            for b in report.bands
        ],
    }


def report_table(report: Report) -> str:
    head = [
        "band",
        "positions",
        "engine",
        "coverage",
        *(f"match {e}" for e in report.elos),
        *(f"brier {e}" for e in report.elos),
        "best_elo",
    ]
    rows = [head]
    for b in report.bands:
        rows.append(
            [
                b.label,
                str(b.positions),
                f"{100 * b.engine:.1f}%",
                f"{100 * b.coverage:.1f}%",
                *(f"{100 * b.bot[e]:.1f}%" if b.positions else "-" for e in report.elos),
                *(f"{b.brier[e]:.3f}" if b.positions else "-" for e in report.elos),
                str(b.best_elo) if b.best_elo is not None else "-",
            ]
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(head))]
    return "\n".join("  ".join(c.rjust(w) for c, w in zip(r, widths, strict=True)) for r in rows)


# --------------------------------------------------------------------------- CLI
def _ints(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in text.split(","))


async def _sample(a: argparse.Namespace, sources: list[Iterator[str]]) -> tuple[list[HumanMove], SampleStats]:
    async with EngineClient(find_engine_binary(a.engine), hash_mb=1, book=False) as client:
        return await sample_positions(
            client,
            sources,
            bands=_ints(a.bands),
            per_band=a.per_band,
            per_game=a.per_game,
            min_ply=a.min_ply,
            max_ply=a.max_ply,
            min_seconds=a.min_seconds,
            seed=a.seed,
        )


async def _measure(a: argparse.Namespace, positions: list[HumanMove]) -> Report:
    async with EngineClient(find_engine_binary(a.engine), hash_mb=64, book=False) as client:
        return await measure(
            client,
            positions,
            bands=_ints(a.bands),
            elos=_ints(a.elos),
            depth=a.depth,
            multipv=a.multipv,
            temperature=a.temperature,
            progress_every=a.progress_every,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample", help="draw human moves from PGN files or URLs")
    s.add_argument("sources", nargs="+")
    s.add_argument("-o", "--out", required=True, type=Path)
    s.add_argument("--per-band", type=int, default=DEFAULT_PER_BAND)
    s.add_argument("--per-game", type=int, default=DEFAULT_PER_GAME)
    s.add_argument("--min-ply", type=int, default=DEFAULT_MIN_PLY)
    s.add_argument("--max-ply", type=int, default=DEFAULT_MAX_PLY)
    s.add_argument("--min-seconds", type=int, default=DEFAULT_MIN_SECONDS)
    s.add_argument("--seed", type=int, default=1)
    m = sub.add_parser("measure", help="score the bot model on sampled human moves")
    m.add_argument("positions", type=Path)
    m.add_argument("-o", "--out", type=Path, help="JSON report")
    m.add_argument("--elos", default=",".join(str(e) for e in DEFAULT_ELOS))
    m.add_argument("--depth", type=int, default=DEFAULT_DEPTH)
    m.add_argument("--multipv", type=int, default=DEFAULT_MULTIPV)
    m.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE, help="T0 of ARCHITECTURE §5.3")
    m.add_argument("--progress-every", type=int, default=100)
    for p in (s, m):
        p.add_argument("--bands", default=",".join(str(x) for x in DEFAULT_BANDS))
        p.add_argument("--engine", help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    a = parser.parse_args(argv)
    if a.cmd == "sample":
        with contextlib.ExitStack() as stack:
            sources = [stack.enter_context(open_source(src)) for src in a.sources]
            positions, stats = asyncio.run(_sample(a, sources))
        write_positions(a.out, positions)
        print(
            f"{a.out}: {len(positions)} positions; games read {stats.games}, used {stats.used}, "
            f"skipped {stats.skipped}, illegal {stats.illegal}"
        )
        return 0
    report = asyncio.run(_measure(a, read_positions(a.positions)))
    print(report_table(report))
    if a.out is not None:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(report_json(report), indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
