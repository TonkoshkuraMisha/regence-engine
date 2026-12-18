"""Minimal PGN reader and game pairing for match statistics (ARCHITECTURE §9.3).

Only the tag pairs are needed: White, Black, Result, Round and FEN. Games are paired by their
`[FEN]` tag (EPD books), so pairing does not depend on the order fastchess writes games in. A game
without the tag started from the initial position (PGN standard), as in `startpos` gauntlets.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

_TAG = re.compile(r'\[(\w+)\s+"((?:[^"\\]|\\.)*)"\]')
_RESULTS = {"1-0", "0-1", "1/2-1/2", "*"}


START_POSITION = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class PairingError(ValueError):
    """The games cannot be turned into colour-reversed pairs."""


@dataclass(frozen=True)
class Game:
    white: str
    black: str
    result: str
    fen: str | None
    round: int | None


@dataclass
class PairedPoints:
    points: list[float] = field(default_factory=list)  # pair points (0..2) for the engine
    unpaired: int = 0  # games left out because their pair is missing (interrupted run)


def _round_number(value: str | None) -> int | None:
    if value is None:
        return None
    head = value.split(".", 1)[0]
    return int(head) if head.isdigit() else None


def parse_pgn(text: str) -> list[Game]:
    """Reads the tag section of every game; movetext (with its comments) is skipped."""
    games: list[Game] = []
    tags: dict[str, str] = {}
    in_movetext = False
    depth = 0  # brace-comment nesting inside movetext
    for raw in text.splitlines():
        line = raw.strip()
        if in_movetext:
            depth = _skip_movetext(line, depth)
            if depth == 0 and _ends_game(line):
                in_movetext = False
            continue
        if not line:
            continue
        if line.startswith("["):
            m = _TAG.fullmatch(line)
            if m is None:
                raise PairingError(f"malformed tag line: {line!r}")
            tags[m.group(1)] = m.group(2).replace('\\"', '"').replace("\\\\", "\\")
            continue
        # First movetext line of a game.
        games.append(_make_game(tags))
        tags = {}
        depth = _skip_movetext(line, 0)
        in_movetext = not (depth == 0 and _ends_game(line))
    if tags:
        games.append(_make_game(tags))
    return games


def _skip_movetext(line: str, depth: int) -> int:
    for ch in line:
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
    return depth


def _ends_game(line: str) -> bool:
    without_comments = re.sub(r"\{[^}]*\}", " ", line)
    tokens = without_comments.split()
    return bool(tokens) and tokens[-1] in _RESULTS


def _make_game(tags: dict[str, str]) -> Game:
    for required in ("White", "Black", "Result"):
        if required not in tags:
            raise PairingError(f"game without a {required} tag: {tags}")
    return Game(
        white=tags["White"],
        black=tags["Black"],
        result=tags["Result"],
        fen=tags.get("FEN"),
        round=_round_number(tags.get("Round")),
    )


def _points_for(game: Game, engine: str) -> float:
    if game.result not in _RESULTS:
        raise PairingError(f"unknown result {game.result!r}")
    if game.result == "*":
        raise PairingError(f"unfinished game (result '*'): {game}")
    if game.result == "1/2-1/2":
        return 0.5
    white_won = game.result == "1-0"
    return 1.0 if white_won == (game.white == engine) else 0.0


def pair_points(games: Sequence[Game], engine: str) -> PairedPoints:
    """Pair points of `engine`, one entry per complete colour-reversed pair."""
    groups: dict[str, list[tuple[int, Game]]] = defaultdict(list)
    for index, g in enumerate(games):
        if engine not in (g.white, g.black):
            raise PairingError(f"game without engine {engine!r}: {g.white} vs {g.black}")
        groups[g.fen if g.fen is not None else START_POSITION].append((index, g))

    out = PairedPoints()
    for fen, members in groups.items():
        ordered = sorted(members, key=lambda item: (item[1].round if item[1].round is not None else item[0], item[0]))
        complete = len(ordered) - len(ordered) % 2
        for i in range(0, complete, 2):
            first, second = ordered[i][1], ordered[i + 1][1]
            if first.white != second.black or first.black != second.white:
                raise PairingError(f"pair from {fen!r} does not reverse colours: {first} / {second}")
            out.points.append(_points_for(first, engine) + _points_for(second, engine))
        out.unpaired += len(ordered) - complete
    return out
