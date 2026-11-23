"""Human opening book per rating band (ARCHITECTURE §5.6): build it from rated games, inspect it.

    uv run python -m tools.book build SOURCE... -o regence_sdk/books/human.rgbook [--max-games N] [--bands ...]
    uv run python -m tools.book info FILE

A source is a PGN file (.pgn, .pgn.gz, .pgn.zst) or an http(s) URL of one (Lichess open database, CC0), read as a
stream. The engine replays every accepted game (`replay`), so positions and moves are exactly the engine's.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gzip
import io
import itertools
import re
import struct
import sys
import time
import urllib.request
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, BinaryIO, NamedTuple

import zstandard

from regence_sdk import EngineClient, EngineCommandError, find_engine_binary

MAGIC = b"RGNBOOK1"
MAX_BANDS = 16
DEFAULT_BANDS: tuple[int, ...] = (1000, 1400, 1800, 2200)
DEFAULT_MAX_PLY = 16
DEFAULT_MIN_SECONDS = 180
DEFAULT_MIN_COUNT = 5
DEFAULT_PRUNE_EVERY = 200_000
FNV_OFFSET = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3
MASK64 = (1 << 64) - 1
PROMOTIONS = "nbrq"  # codes 1..4
ENTRY = struct.Struct("<QHBBI")
_UCI = re.compile(r"^([a-h][1-8])([a-h][1-8])([nbrq]?)$")
_TAG = re.compile(r'^\[\s*([A-Za-z0-9_]+)\s+"((?:[^"\\]|\\.)*)"\s*\]\s*$')
_COMMENT = re.compile(r"\{[^}]*\}|;[^\n]*")
_NAG = re.compile(r"\$\d+")
_MOVE_NUMBER = re.compile(r"^\d+\.+")
_RESULTS = frozenset({"1-0", "0-1", "1/2-1/2", "*"})


class BookFormatError(ValueError):
    """The bytes are not a valid book file (ARCHITECTURE §5.6)."""


# --------------------------------------------------------------------------- keys, codes, bands
def fnv1a64(data: bytes) -> int:
    h = FNV_OFFSET
    for b in data:
        h = ((h ^ b) * FNV_PRIME) & MASK64
    return h


def fen_key(fen: str) -> int:
    """Book key of a position: FNV-1a 64 of its first four FEN fields."""
    fields = fen.split()
    if len(fields) < 4:
        raise ValueError(f"FEN needs at least four fields: {fen!r}")
    return fnv1a64(" ".join(fields[:4]).encode())


def _square(name: str) -> int:
    return (ord(name[0]) - ord("a")) + 8 * (int(name[1]) - 1)


def move_code(uci: str) -> int:
    found = _UCI.match(uci)
    if found is None:
        raise ValueError(f"not a UCI move: {uci!r}")
    promo = PROMOTIONS.index(found.group(3)) + 1 if found.group(3) else 0
    return _square(found.group(1)) | _square(found.group(2)) << 6 | promo << 12


def code_uci(code: int) -> str:
    promo = code >> 12
    if not 0 <= code < 1 << 16 or promo > len(PROMOTIONS):
        raise ValueError(f"invalid move code {code}")

    def name(sq: int) -> str:
        return "abcdefgh"[sq % 8] + str(sq // 8 + 1)

    return name(code & 63) + name(code >> 6 & 63) + (PROMOTIONS[promo - 1] if promo else "")


def band_index(rating: int, bounds: Sequence[int]) -> int:
    """Band of a rating: the last band whose lower bound is at most the rating; band 0 below every bound."""
    index = 0
    for i, lo in enumerate(bounds):
        if rating >= lo:
            index = i
    return index


# --------------------------------------------------------------------------- PGN filtering
def game_duration(time_control: str) -> int | None:
    """Estimated seconds per player of a PGN TimeControl `base[+inc]`: base + 40·inc; None when unknown."""
    found = re.fullmatch(r"(\d+)(?:\+(\d+))?", time_control)
    if found is None:
        return None
    return int(found.group(1)) + 40 * int(found.group(2) or 0)


def accept_game(tags: Mapping[str, str], min_seconds: int) -> tuple[int, int] | None:
    """Both ratings of a rated standard game from the initial position that is slow enough, else None."""
    if "FEN" in tags or tags.get("Variant", "Standard") != "Standard":
        return None
    duration = game_duration(tags.get("TimeControl", "-"))
    if duration is None or duration < min_seconds:
        return None
    white, black = tags.get("WhiteElo", ""), tags.get("BlackElo", "")
    if not (white.isdigit() and black.isdigit()):
        return None
    return int(white), int(black)


def san_moves(movetext: str, max_ply: int) -> list[str] | None:
    """The first `max_ply` SAN moves of a movetext (comments, NAGs, numbers and suffixes dropped);
    None when it has variations (database games have none)."""
    text = _NAG.sub(" ", _COMMENT.sub(" ", movetext))
    if "(" in text or ")" in text:
        return None
    moves: list[str] = []
    for token in text.split():
        token = _MOVE_NUMBER.sub("", token)
        if not token:
            continue
        if token in _RESULTS or len(moves) >= max_ply:
            break
        moves.append(token.rstrip("!?"))
    return moves


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", r"\1", value)


class RawGame(NamedTuple):
    tags: dict[str, str]
    movetext: str


def iter_games(lines: Iterable[str]) -> Iterator[RawGame]:
    """Games of a PGN stream: the tag pairs and the raw movetext of each. A game ends where the next tag section
    starts (a tag line outside a comment after some movetext) or at the end of the stream."""
    tags: dict[str, str] = {}
    movetext: list[str] = []
    open_braces = 0  # unclosed `{` in the movetext so far
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("[") and open_braces == 0:
            found = _TAG.match(stripped)
            if found is not None:
                if movetext:
                    yield RawGame(tags, " ".join(movetext))
                    tags, movetext = {}, []
                tags[found.group(1)] = _unescape(found.group(2))
                continue
        movetext.append(stripped)
        open_braces = max(0, open_braces + stripped.count("{") - stripped.count("}"))
    if movetext or tags:
        yield RawGame(tags, " ".join(movetext))


# --------------------------------------------------------------------------- file format
@dataclass(frozen=True)
class BookData:
    bounds: tuple[int, ...]
    max_ply: int
    counts: dict[tuple[int, int, int], int] = field(default_factory=dict)  # (key, band, move code) -> count


def encode_book(data: BookData) -> bytes:
    b = len(data.bounds)
    out = bytearray(MAGIC)
    out += struct.pack(f"<I{b}iIQ", b, *data.bounds, data.max_ply, len(data.counts))
    for (key, band, code), count in sorted(data.counts.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
        out += ENTRY.pack(key, code, band, 0, count)
    return bytes(out)


def decode_book(raw: bytes) -> BookData:
    if len(raw) < 12 or raw[:8] != MAGIC:
        raise BookFormatError("not a book file (magic)")
    (b,) = struct.unpack_from("<I", raw, 8)
    if not 1 <= b <= MAX_BANDS:
        raise BookFormatError(f"band count {b} outside 1..{MAX_BANDS}")
    head = 12 + 4 * b + 12
    if len(raw) < head:
        raise BookFormatError("truncated header")
    bounds = struct.unpack_from(f"<{b}i", raw, 12)
    if any(x >= y for x, y in itertools.pairwise(bounds)):
        raise BookFormatError("band bounds are not strictly increasing")
    max_ply, n = struct.unpack_from("<IQ", raw, 12 + 4 * b)
    if len(raw) != head + ENTRY.size * n:
        raise BookFormatError(f"file size {len(raw)} does not match {n} entries")
    counts: dict[tuple[int, int, int], int] = {}
    previous: tuple[int, int, int] | None = None
    for i in range(n):
        key, code, band, pad, count = ENTRY.unpack_from(raw, head + ENTRY.size * i)
        if band >= b or count == 0 or pad != 0 or code >> 12 > len(PROMOTIONS):
            raise BookFormatError(f"invalid entry {i}")
        current = (key, band, code)
        if previous is not None and current <= previous:
            raise BookFormatError(f"entries not sorted or duplicated at {i}")
        previous = current
        counts[current] = count
    return BookData(bounds=tuple(bounds), max_ply=max_ply, counts=counts)


def write_book(path: Path, data: BookData) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_book(data))


def read_book(path: Path) -> BookData:
    return decode_book(path.read_bytes())


# --------------------------------------------------------------------------- counting
class BookCounter:
    """Occurrences of (position, band, move); singletons are dropped every `prune_every` games to bound memory."""

    def __init__(self, bounds: Sequence[int], prune_every: int = DEFAULT_PRUNE_EVERY) -> None:
        self.bounds = tuple(bounds)
        self.prune_every = prune_every
        self.games = 0
        self.max_ply = 0
        self._counts: dict[int, int] = {}  # key << 24 | band << 16 | code

    def add_game(self, fens: Sequence[str], ucis: Sequence[str], white_elo: int, black_elo: int) -> None:
        """`fens[i]` is the position before `ucis[i]`; White moves first in `fens[0]`."""
        bands = (band_index(white_elo, self.bounds), band_index(black_elo, self.bounds))
        counts = self._counts
        for fen, uci in zip(fens, ucis, strict=True):
            mover = 0 if fen.split()[1] == "w" else 1
            packed = fen_key(fen) << 24 | bands[mover] << 16 | move_code(uci)
            counts[packed] = counts.get(packed, 0) + 1
        self.max_ply = max(self.max_ply, len(ucis))
        self.games += 1
        if self.games % self.prune_every == 0:
            self._counts = {k: c for k, c in counts.items() if c > 1}

    def finish(self, min_count: int) -> BookData:
        counts = {
            (packed >> 24, packed >> 16 & 0xFF, packed & 0xFFFF): c
            for packed, c in self._counts.items()
            if c >= min_count
        }
        return BookData(bounds=self.bounds, max_ply=self.max_ply, counts=counts)


# --------------------------------------------------------------------------- building
@dataclass
class BuildStats:
    games: int = 0  # games read
    used: int = 0  # replayed and counted
    skipped: int = 0  # rejected by accept_game or with variations
    illegal: int = 0  # a move the engine could not play


async def build_book(
    client: EngineClient,
    sources: Iterable[Iterable[str]],
    *,
    bands: Sequence[int] = DEFAULT_BANDS,
    max_ply: int = DEFAULT_MAX_PLY,
    min_seconds: int = DEFAULT_MIN_SECONDS,
    min_count: int = DEFAULT_MIN_COUNT,
    max_games: int | None = None,
    prune_every: int = DEFAULT_PRUNE_EVERY,
    progress_every: int = 0,
) -> tuple[BookData, BuildStats]:
    counter = BookCounter(bands, prune_every)
    stats = BuildStats()
    started = time.monotonic()
    for lines in sources:
        for game in iter_games(lines):
            if max_games is not None and stats.games >= max_games:
                break
            stats.games += 1
            if progress_every and stats.games % progress_every == 0:
                rate = stats.games / max(1e-9, time.monotonic() - started)
                print(f"{stats.games} games read, {stats.used} used ({rate:.0f}/s)", file=sys.stderr)
            ratings = accept_game(game.tags, min_seconds)
            moves = san_moves(game.movetext, max_ply) if ratings is not None else None
            if ratings is None or moves is None:
                stats.skipped += 1
                continue
            if not moves:
                continue
            try:
                replay = await client.replay(moves)
            except EngineCommandError:
                stats.illegal += 1
                continue
            fens = [replay.fen, *(p.fen for p in replay.plies[:-1])]
            counter.add_game(fens, [p.uci for p in replay.plies], *ratings)
            stats.used += 1
    data = counter.finish(min_count)
    return BookData(bounds=data.bounds, max_ply=max_ply, counts=data.counts), stats


@contextlib.contextmanager
def open_source(source: str) -> Iterator[Iterator[str]]:
    """Lines of a PGN file or URL (.pgn, .pgn.gz, .pgn.zst), decompressed as a stream."""
    with contextlib.ExitStack() as stack:
        raw: BinaryIO
        if source.startswith(("http://", "https://")):
            request = urllib.request.Request(source, headers={"User-Agent": "regence-book-builder"})
            raw = stack.enter_context(urllib.request.urlopen(request, timeout=60))
        else:
            raw = stack.enter_context(Path(source).open("rb"))
        name = source.lower()
        stream: IO[bytes] | gzip.GzipFile
        if name.endswith(".zst"):
            stream = stack.enter_context(zstandard.ZstdDecompressor().stream_reader(raw))
        elif name.endswith(".gz"):
            stream = stack.enter_context(gzip.GzipFile(fileobj=raw))
        else:
            stream = raw
        yield iter(io.TextIOWrapper(stream, encoding="utf-8", errors="replace"))


async def _build(a: argparse.Namespace, sources: list[Iterator[str]]) -> tuple[BookData, BuildStats]:
    async with EngineClient(find_engine_binary(a.engine), hash_mb=1, book=False) as client:
        return await build_book(
            client,
            sources,
            bands=tuple(int(x) for x in a.bands.split(",")),
            max_ply=a.max_ply,
            min_seconds=a.min_seconds,
            min_count=a.min_count,
            max_games=a.max_games,
            prune_every=a.prune_every,
            progress_every=a.progress_every,
        )


def _build_command(a: argparse.Namespace) -> int:
    with contextlib.ExitStack() as stack:
        sources = [stack.enter_context(open_source(s)) for s in a.sources]
        data, stats = asyncio.run(_build(a, sources))
    out = Path(a.out)
    write_book(out, data)
    print(
        f"{out}: {len(data.counts)} entries, {out.stat().st_size / 1e6:.1f} MB; games read {stats.games}, "
        f"used {stats.used}, skipped {stats.skipped}, illegal {stats.illegal}"
    )
    return 0


def band_label(band: int, bounds: Sequence[int]) -> str:
    """Ratings a band holds: band 0 also takes every rating below its bound, the last one is open."""
    if len(bounds) == 1:
        return "all"
    if band == 0:
        return f"<{bounds[1]}"
    if band == len(bounds) - 1:
        return f"{bounds[band]}+"
    return f"{bounds[band]}-{bounds[band + 1] - 1}"


def _info(path: Path) -> int:
    try:
        data = read_book(path)
    except (OSError, BookFormatError) as e:
        print(f"{path}: {e}", file=sys.stderr)
        return 1
    print(f"{path}: {len(data.counts)} entries, max ply {data.max_ply}")
    for band, lo in enumerate(data.bounds):
        entries = [(k, c) for k, c in data.counts.items() if k[1] == band]
        positions = len({k[0] for k, _ in entries})
        total = sum(c for _, c in entries)
        label = band_label(band, data.bounds)
        print(f"  band {label} (from {lo}): {len(entries)} moves in {positions} positions, {total} occurrences")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build a book from PGN files or URLs")
    b.add_argument("sources", nargs="+")
    b.add_argument("-o", "--out", required=True)
    b.add_argument("--bands", default=",".join(str(x) for x in DEFAULT_BANDS), help="lower bounds, increasing")
    b.add_argument("--max-ply", type=int, default=DEFAULT_MAX_PLY)
    b.add_argument("--min-seconds", type=int, default=DEFAULT_MIN_SECONDS)
    b.add_argument("--min-count", type=int, default=DEFAULT_MIN_COUNT)
    b.add_argument("--max-games", type=int)
    b.add_argument("--prune-every", type=int, default=DEFAULT_PRUNE_EVERY)
    b.add_argument("--progress-every", type=int, default=100_000)
    b.add_argument("--engine", help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    i = sub.add_parser("info", help="summary of a book file")
    i.add_argument("file", type=Path)
    a = parser.parse_args(argv)
    if a.cmd == "build":
        return _build_command(a)
    return _info(a.file)


if __name__ == "__main__":
    sys.exit(main())
