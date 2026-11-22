"""Tuning dataset: quiet positions from finished games, labelled with the result (ARCHITECTURE §10.1).

uv run python -m tools.dataset build [--pgn GLOB ...] [--out FILE] [--per-game N] [--skip-plies K] [--seed S]
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import gzip
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from regence_sdk import EngineClient, EngineCommandError, find_engine_binary, parse_pgn
from tools.fetch import CACHE, REPO_ROOT

DEFAULT_SOURCES = (".cache/matches/*/games.pgn", ".cache/campaigns/*/*/chunk-*/games.pgn")
DEFAULT_OUT = CACHE / "dataset" / "positions.txt"
LABELS = {"1-0": 1.0, "1/2-1/2": 0.5, "0-1": 0.0}
SEPARATOR = " | "


class DatasetStats(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    files: int
    games: int
    unfinished: int  # result "*"
    illegal: int  # a move the engine rejected
    candidates: int  # quiet positions after the skipped plies
    positions: int  # written
    duplicates: int
    labels: dict[str, int]


def read_pgn_text(path: Path) -> str:
    """A PGN file, plain or gzip-compressed (`.gz`, as campaign results are published)."""
    if path.suffix == ".gz":
        return gzip.decompress(path.read_bytes()).decode("utf-8")
    return path.read_text(encoding="utf-8")


def game_label(result: str) -> float | None:
    """The result for White: 1.0, 0.5 or 0.0; None for an unfinished game."""
    return LABELS.get(result)


def fen_key(fen: str) -> str:
    """The FEN without the move counters, which do not change the evaluation."""
    return " ".join(fen.split()[:4])


def format_line(fen: str, label: float) -> str:
    return f"{fen}{SEPARATOR}{label:.1f}"


def parse_line(line: str) -> tuple[str, float]:
    fen, sep, label = line.rpartition(SEPARATOR)
    try:
        value = float(label)
    except ValueError:
        value = -1.0
    if not sep or len(fen.split()) != 6 or value not in LABELS.values():
        raise ValueError(f"not a dataset line: {line!r}")
    return fen, value


def sample_plies(candidates: Sequence[int], k: int, rng: random.Random) -> list[int]:
    """At most `k` of the candidate plies, without replacement, in game order."""
    if len(candidates) <= k:
        return list(candidates)
    return sorted(rng.sample(list(candidates), k))


async def build_dataset(
    client: EngineClient, files: Sequence[Path], out: Path, *, per_game: int, skip_plies: int, seed: int
) -> DatasetStats:
    """Writes the dataset to `out` and its counts to `out` with the suffix `.json`."""
    seen: set[str] = set()
    lines: list[str] = []
    counts = {"games": 0, "unfinished": 0, "illegal": 0, "candidates": 0, "duplicates": 0}
    labels = {f"{v:.1f}": 0 for v in LABELS.values()}
    for path in files:
        text = await asyncio.to_thread(read_pgn_text, path)
        for index, game in enumerate(parse_pgn(text)):
            counts["games"] += 1
            label = game_label(game.result)
            if label is None:
                counts["unfinished"] += 1
                continue
            try:
                replay = await client.replay([m.san for m in game.moves], fen=game.start_fen, quiet=True)
            except EngineCommandError:
                counts["illegal"] += 1
                continue
            candidates = [i for i, ply in enumerate(replay.plies) if i >= skip_plies and ply.quiet]
            counts["candidates"] += len(candidates)
            rng = random.Random(f"{seed}:{path}:{index}")
            for i in sample_plies(candidates, per_game, rng):
                fen = replay.plies[i].fen
                key = fen_key(fen)
                if key in seen:
                    counts["duplicates"] += 1
                    continue
                seen.add(key)
                lines.append(format_line(fen, label))
                labels[f"{label:.1f}"] += 1
    stats = DatasetStats(files=len(files), positions=len(lines), labels=labels, **counts)
    await asyncio.to_thread(write_dataset, out, lines, stats)
    return stats


def write_dataset(out: Path, lines: Sequence[str], stats: DatasetStats) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
    out.with_suffix(".json").write_text(json.dumps(stats.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")


def expand(patterns: Sequence[str]) -> list[Path]:
    files: list[Path] = []
    for pattern in patterns:
        base = pattern if Path(pattern).is_absolute() else str(REPO_ROOT / pattern)
        files += sorted(Path(p) for p in glob.glob(base))
    return files


async def _main(a: argparse.Namespace) -> int:
    files = expand(a.pgn or DEFAULT_SOURCES)
    if not files:
        print("no PGN files found", file=sys.stderr)
        return 1
    async with EngineClient(find_engine_binary(), command_timeout=600.0) as client:
        stats = await build_dataset(
            client, files, Path(a.out), per_game=a.per_game, skip_plies=a.skip_plies, seed=a.seed
        )
    print(json.dumps(stats.model_dump(mode="json"), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="quiet labelled positions from PGN files")
    b.add_argument("--pgn", action="append", help="file or glob, repeatable (default: all match and campaign PGNs)")
    b.add_argument("--out", default=str(DEFAULT_OUT))
    b.add_argument("--per-game", type=int, default=10)
    b.add_argument("--skip-plies", type=int, default=8)
    b.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    return asyncio.run(_main(args))


if __name__ == "__main__":
    sys.exit(main())
