"""PGN import and export (ARCHITECTURE §7): read games for the coach, write coached games back.

Written from scratch after the export format of the PGN standard. Only the mainline is kept: variations are
skipped on import. Moves stay in the SAN of the file; ``replay_game`` turns them into UCI moves and positions.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .coach_interpreter import COACH_DEPTH, CoachInterpreter
from .engine_client import EngineClient
from .schemas import MoveClassification, MoveExplanation, ReplayResult, Side

PgnResult = Literal["1-0", "0-1", "1/2-1/2", "*"]
RESULTS: tuple[str, ...] = ("1-0", "0-1", "1/2-1/2", "*")
LINE_WIDTH = 80
# Suffix annotations and the NAGs they stand for (PGN standard, section 10).
GLYPH_NAGS: dict[str, int] = {"!!": 3, "??": 4, "!?": 5, "?!": 6, "!": 1, "?": 2}
# NAGs the coach adds: $6 dubious, $2 poor, $4 very poor.
CLASSIFICATION_NAGS: dict[MoveClassification, int] = {
    MoveClassification.INACCURACY: 6,
    MoveClassification.MISTAKE: 2,
    MoveClassification.BLUNDER: 4,
}

# A move number: digits with their dots ("12.", "12...") or digits alone; never the zeros of "0-0" castling.
_MOVE_NUMBER = re.compile(r"^\d+(?:\.+|$)")
_TAG = re.compile(r'^\[\s*([A-Za-z0-9_]+)\s+"((?:[^"\\]|\\.)*)"\s*\]$')
_DELIMITERS = "{}();$"


class PgnError(ValueError):
    """The text is not a valid PGN game; the message names the line."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PgnMove(_Model):
    san: str
    nags: tuple[int, ...] = ()
    comments: tuple[str, ...] = ()


class PgnGame(_Model):
    tags: tuple[tuple[str, str], ...] = ()
    comment: str | None = None  # before the first move
    moves: tuple[PgnMove, ...] = ()
    result: PgnResult = "*"

    def tag(self, name: str) -> str | None:
        return next((value for key, value in self.tags if key == name), None)

    @property
    def start_fen(self) -> str | None:
        return self.tag("FEN")


class CoachedGame(_Model):
    game: PgnGame  # the input game with one coach comment (and NAG) added to every coached move
    plies: tuple[int, ...]  # index in game.moves of each explanation
    explanations: tuple[MoveExplanation, ...]


# ------------------------------------------------------------------------------------------ parsing


def _normalise(text: str) -> str:
    return " ".join(text.split())


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.line = 1
        self.last_line = 1  # line of the last token read

    def eof(self) -> bool:
        return self.pos >= len(self.text)

    def peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def advance(self) -> str:
        c = self.text[self.pos]
        self.pos += 1
        if c == "\n":
            self.line += 1
        return c

    def skip_space(self) -> None:
        while not self.eof() and self.peek().isspace():
            self.advance()

    def read_line(self) -> str:
        start = self.pos
        while not self.eof() and self.peek() != "\n":
            self.advance()
        return self.text[start : self.pos]

    def read_until(self, end: str, opened_at: int, what: str) -> str:
        start = self.pos
        while not self.eof() and self.peek() != end:
            self.advance()
        if self.eof():
            raise PgnError(opened_at, f"unterminated {what}")
        body = self.text[start : self.pos]
        self.advance()
        return body

    def read_symbol(self) -> str:
        start = self.pos
        while not self.eof() and not self.peek().isspace() and self.peek() not in _DELIMITERS:
            self.advance()
        return self.text[start : self.pos]


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", r"\1", value)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _split_glyphs(token: str) -> tuple[str, list[int]]:
    """A SAN token without its suffix annotation, and the NAG of that annotation."""
    for glyph, nag in GLYPH_NAGS.items():
        if token.endswith(glyph) and len(token) > len(glyph):
            return token[: -len(glyph)], [nag]
    return token, []


class _GameBuilder:
    def __init__(self, tags: list[tuple[str, str]]) -> None:
        self.tags = tags
        self.comments_before: list[str] = []
        self.moves: list[tuple[str, list[int], list[str]]] = []

    def comment(self, text: str) -> None:
        if self.moves:
            self.moves[-1][2].append(text)
        else:
            self.comments_before.append(text)

    def nag(self, line: int, value: int) -> None:
        if not self.moves:
            raise PgnError(line, "NAG before the first move")
        self.moves[-1][1].append(value)

    def build(self, result: str) -> PgnGame:
        return PgnGame(
            tags=tuple(self.tags),
            comment=" ".join(self.comments_before) if self.comments_before else None,
            moves=tuple(PgnMove(san=san, nags=tuple(nags), comments=tuple(c)) for san, nags, c in self.moves),
            result=result,  # type: ignore[arg-type]  # checked against RESULTS by the caller
        )


def _read_tags(r: _Reader) -> list[tuple[str, str]]:
    tags: list[tuple[str, str]] = []
    while r.peek() == "[":
        line = r.line
        found = _TAG.match(r.read_line().strip())
        if found is None:
            raise PgnError(line, "malformed tag pair")
        tags.append((found.group(1), _unescape(found.group(2))))
        r.skip_space()
    return tags


def _read_game(r: _Reader) -> PgnGame:
    game = _GameBuilder(_read_tags(r))
    variations: list[int] = []  # line of each open "("
    while True:
        r.skip_space()
        if r.eof():
            raise PgnError(r.last_line, "game has no result")
        line = r.line
        r.last_line = line
        c = r.peek()
        if c == "{":
            r.advance()
            text = _normalise(r.read_until("}", line, "comment"))
            if not variations:
                game.comment(text)
        elif c == ";":
            r.advance()
            text = _normalise(r.read_line())
            if not variations:
                game.comment(text)
        elif c == "(":
            r.advance()
            variations.append(line)
        elif c == ")":
            r.advance()
            if not variations:
                raise PgnError(line, "')' without '('")
            variations.pop()
        elif c == "$":
            r.advance()
            digits = r.read_symbol()
            if not digits.isdigit():
                raise PgnError(line, f"malformed NAG ${digits}")
            if not variations:
                game.nag(line, int(digits))
        elif c == "}":
            raise PgnError(line, "'}' without '{'")
        else:
            token = r.read_symbol()
            if token in RESULTS:
                if variations:
                    raise PgnError(variations[-1], "unterminated variation")
                tagged = dict(game.tags).get("Result")
                if tagged is not None and tagged != token:
                    raise PgnError(line, f"result {token} differs from the Result tag {tagged}")
                return game.build(token)
            token = _MOVE_NUMBER.sub("", token)
            if not token:
                continue
            san, nags = _split_glyphs(token)
            if not variations:
                game.moves.append((san, nags, []))


def parse_pgn(text: str) -> list[PgnGame]:
    """Every game of a PGN text (mainline only)."""
    r = _Reader(text.lstrip("﻿"))
    games: list[PgnGame] = []
    while True:
        r.skip_space()
        if r.eof():
            return games
        games.append(_read_game(r))


# ------------------------------------------------------------------------------------------ writing


def _start(game: PgnGame) -> tuple[int, Side]:
    fields = (game.start_fen or "").split()
    side: Side = "black" if len(fields) > 1 and fields[1] == "b" else "white"
    number = int(fields[5]) if len(fields) > 5 and fields[5].isdigit() and int(fields[5]) > 0 else 1
    return number, side


def _comment_words(text: str) -> list[str]:
    words = _normalise(text.replace("}", ")")).split(" ")
    words[0] = "{" + words[0]
    words[-1] += "}"
    return words


def _movetext_words(game: PgnGame) -> Iterator[str]:
    number, side = _start(game)
    needs_number = True
    if game.comment is not None:
        yield from _comment_words(game.comment)
    for move in game.moves:
        # The move number and its move form one word, so a line never ends between them.
        if side == "white":
            yield f"{number}. {move.san}"
        elif needs_number:
            yield f"{number}... {move.san}"
        else:
            yield move.san
        yield from (f"${n}" for n in move.nags)
        for comment in move.comments:
            yield from _comment_words(comment)
        needs_number = bool(move.comments)
        if side == "black":
            number += 1
        side = "black" if side == "white" else "white"
    yield game.result


def write_pgn(game: PgnGame) -> str:
    """The game in PGN export format, followed by a blank line."""
    out = [f'[{key} "{_escape(game.result if key == "Result" else value)}"]' for key, value in game.tags]
    if out:
        out.append("")
    line = ""
    for word in _movetext_words(game):
        if line and len(line) + 1 + len(word) > LINE_WIDTH:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    out.append(line)
    return "\n".join(out) + "\n\n"


# ------------------------------------------------------------------------------------------ engine


async def replay_game(client: EngineClient, game: PgnGame) -> ReplayResult:
    """UCI moves and positions of the game, from its FEN tag or the start position."""
    return await client.replay([m.san for m in game.moves], fen=game.start_fen)


async def coach_game(
    client: EngineClient,
    game: PgnGame,
    *,
    depth: int = COACH_DEPTH,
    multipv: int = 3,
    side: Side | None = None,
    coach: CoachInterpreter | None = None,
) -> CoachedGame:
    """Explains every move of the game (or of one side) and returns it annotated for export."""
    coach = coach or CoachInterpreter()
    replay = await replay_game(client, game)
    ucis = [p.uci for p in replay.plies]
    first: Side = "black" if replay.fen.split()[1] == "b" else "white"
    moves = list(game.moves)
    plies: list[int] = []
    explanations: list[MoveExplanation] = []
    for i, uci in enumerate(ucis):
        mover: Side = first if i % 2 == 0 else ("black" if first == "white" else "white")
        if side is not None and mover != side:
            continue
        expl = await coach.explain_move(client, uci, game.start_fen, ucis[:i], depth=depth, multipv=multipv)
        nags = moves[i].nags
        extra = CLASSIFICATION_NAGS.get(expl.classification)
        if extra is not None and extra not in nags:
            nags = (*nags, extra)
        moves[i] = moves[i].model_copy(
            update={"nags": nags, "comments": (*moves[i].comments, _normalise(expl.summary))}
        )
        plies.append(i)
        explanations.append(expl)
    return CoachedGame(
        game=game.model_copy(update={"moves": tuple(moves)}), plies=tuple(plies), explanations=tuple(explanations)
    )
