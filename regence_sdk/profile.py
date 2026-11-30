"""Player profile over many coached games (ARCHITECTURE.md §7, M18).

Where a player loses points: by game phase, by the tactics allowed or missed, by evaluation domain and by the time
spent on a move, and the three main weaknesses. Computed from the games given; nothing is stored.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .coach_texts import Language, coach_texts
from .pgn import CoachedGame, PgnGame
from .report import move_accuracy
from .schemas import MoveClassification, MoveExplanation, Side

Phase = Literal["opening", "middlegame", "endgame"]
TimeBucket = Literal["fast", "normal", "slow"]
WeaknessKind = Literal["allowed", "missed", "domain"]

PHASES: tuple[Phase, ...] = ("opening", "middlegame", "endgame")
TIME_BUCKETS: tuple[TimeBucket, ...] = ("fast", "normal", "slow")
ERRORS = frozenset({MoveClassification.INACCURACY, MoveClassification.MISTAKE, MoveClassification.BLUNDER})
OPENING_LAST_MOVE = 12
ENDGAME_MATERIAL = 26  # non-pawn material of both sides together, in pawns (N, B 3, R 5, Q 9)
FAST_S, SLOW_S = 10.0, 60.0
MIN_WEAKNESS_ERRORS = 2
_PIECE_VALUES = {"n": 3, "b": 3, "r": 5, "q": 9}
_CLOCK = re.compile(r"\[%clk\s+(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)\]")


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Tally(_Model):
    moves: int
    errors: int
    accuracy: float | None  # None without moves


class Weakness(_Model):
    kind: WeaknessKind
    name: str  # a motif (allowed / missed) or an evaluation domain or "mate"
    errors: int
    win_prob_loss: float  # summed over those errors, percentage points
    message: str


class PlayerProfile(_Model):
    player: str | None
    games: int
    moves: int
    errors: int
    counts: dict[MoveClassification, int]
    accuracy: float | None
    acpl: int
    phases: dict[Phase, Tally]
    allowed: dict[str, int]  # motif -> errors where the move allowed it (or ignored it as a threat)
    missed: dict[str, int]  # motif -> errors where the best move had it
    domains: dict[str, int]  # first insight term -> errors
    time: dict[TimeBucket, Tally] | None
    weaknesses: list[Weakness]
    language: Language
    summary: list[str]


def phase_of(fen: str) -> Phase:
    """The game phase of the position before a move (§7): by move number, then by the pieces left."""
    fields = fen.split()
    if int(fields[5]) <= OPENING_LAST_MOVE:
        return "opening"
    material = sum(_PIECE_VALUES.get(c.lower(), 0) for c in fields[0])
    return "endgame" if material <= ENDGAME_MATERIAL else "middlegame"


def clock_seconds(comments: Sequence[str]) -> float | None:
    """The `[%clk h:mm:ss]` value of a move's comments, in seconds."""
    for comment in comments:
        m = _CLOCK.search(comment)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return None


def increment_seconds(time_control: str | None) -> float:
    """The increment of a PGN `TimeControl` tag ("300+3" -> 3); 0 when there is none."""
    if time_control and "+" in time_control:
        try:
            return float(time_control.split("+", 1)[1])
        except ValueError:
            return 0.0
    return 0.0


def bucket_of(seconds: float) -> TimeBucket:
    return "fast" if seconds < FAST_S else ("slow" if seconds > SLOW_S else "normal")


def player_side(game: PgnGame, player: str | None) -> Side | None:
    """The side whose White/Black tag is `player` (case and surrounding blanks ignored), or None."""
    if player is None:
        return None
    wanted = player.strip().lower()
    for side, tag in (("white", "White"), ("black", "Black")):
        value = game.tag(tag)
        if value is not None and value.strip().lower() == wanted:
            return "white" if side == "white" else "black"
    return None


def _tally(expls: Sequence[MoveExplanation]) -> Tally:
    if not expls:
        return Tally(moves=0, errors=0, accuracy=None)
    return Tally(
        moves=len(expls),
        errors=sum(e.classification in ERRORS for e in expls),
        accuracy=round(sum(move_accuracy(e.win_prob_loss) for e in expls) / len(expls), 1),
    )


def player_profile(games: Sequence[CoachedGame], player: str | None = None, language: Language = "en") -> PlayerProfile:
    """The profile of `player` (a `White`/`Black` tag value) over the coached games; every move when None."""
    texts = coach_texts(language)
    mine: list[MoveExplanation] = []
    used: dict[int, float] = {}  # index in `mine` -> seconds spent on the move
    games_counted = 0
    for game in games:
        side = player_side(game.game, player)
        if player is not None and side is None:
            continue
        games_counted += 1
        inc = increment_seconds(game.game.tag("TimeControl"))
        clocks = [clock_seconds(m.comments) for m in game.game.moves]
        for ply, e in zip(game.plies, game.explanations, strict=True):
            if side is not None and e.side_to_move != side:
                continue
            previous = clocks[ply - 2] if ply >= 2 else None
            now = clocks[ply]
            if previous is not None and now is not None:
                used[len(mine)] = max(0.0, previous - now + inc)
            mine.append(e)

    errors = [e for e in mine if e.classification in ERRORS]
    allowed: dict[str, int] = {}
    missed: dict[str, int] = {}
    domains: dict[str, int] = {}
    loss: dict[tuple[WeaknessKind, str], float] = {}
    for e in errors:
        # Each (kind, motif) once per error: an ignored threat and an allowed motif may name the same fork.
        named: set[tuple[WeaknessKind, str]] = {
            ("missed" if t.kind == "missed" else "allowed", t.motif) for t in e.tactics if t.motif is not None
        }
        for kind, motif in sorted(named):
            table = missed if kind == "missed" else allowed
            table[motif] = table.get(motif, 0) + 1
            loss[(kind, motif)] = loss.get((kind, motif), 0.0) + e.win_prob_loss
        if e.insights:
            term = e.insights[0].term
            domains[term] = domains.get(term, 0) + 1
            loss[("domain", term)] = loss.get(("domain", term), 0.0) + e.win_prob_loss

    candidates: list[tuple[WeaknessKind, str, int]] = [
        *(("allowed", k, n) for k, n in allowed.items()),
        *(("missed", k, n) for k, n in missed.items()),
        *(("domain", k, n) for k, n in domains.items()),
    ]
    ranked = sorted(
        (c for c in candidates if c[2] >= MIN_WEAKNESS_ERRORS),
        key=lambda c: (-c[2], -loss[(c[0], c[1])], c[0], c[1]),
    )[:3]
    weaknesses = [
        Weakness(
            kind=kind,
            name=name,
            errors=n,
            win_prob_loss=round(loss[(kind, name)], 1),
            message=texts.profile_weakness(kind, name, n),
        )
        for kind, name, n in ranked
    ]

    phases = {ph: _tally([e for e in mine if phase_of(e.fen) == ph]) for ph in PHASES}
    time: dict[TimeBucket, Tally] | None = None
    if used:
        time = {b: _tally([mine[i] for i, s in used.items() if bucket_of(s) == b]) for b in TIME_BUCKETS}
    counts = {cls: sum(1 for e in mine if e.classification == cls) for cls in MoveClassification}
    total = _tally(mine)
    acpl = round(sum(e.delta_cp for e in mine) / len(mine)) if mine else 0

    summary = [texts.profile_header(player, games_counted, len(mine), total.accuracy, acpl)]
    summary.append(texts.profile_errors(counts))
    summary += [texts.profile_phase(ph, phases[ph].moves, phases[ph].errors, phases[ph].accuracy) for ph in PHASES]
    if time is not None:
        summary += [texts.profile_time(b, time[b].moves, time[b].errors) for b in TIME_BUCKETS]
    summary.append(texts.profile_weaknesses_title() if weaknesses else texts.profile_no_weakness())
    summary += [f"{i}. {w.message}" for i, w in enumerate(weaknesses, 1)]

    return PlayerProfile(
        player=player,
        games=games_counted,
        moves=len(mine),
        errors=len(errors),
        counts=counts,
        accuracy=total.accuracy,
        acpl=acpl,
        phases=phases,
        allowed=allowed,
        missed=missed,
        domains=domains,
        time=time,
        weaknesses=weaknesses,
        language=language,
        summary=summary,
    )
