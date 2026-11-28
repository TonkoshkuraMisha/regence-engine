"""Training set from the player's own mistakes (ARCHITECTURE.md §7, M18).

Every mistake or blunder of the player becomes a "find the best move" exercise: a PGN game that starts from the
position before the mistake, with the best line as its moves and the schedule (spaced repetition) in its tags.
The file is the whole state: no database.
"""

from __future__ import annotations

import datetime
from collections.abc import Sequence

from .pgn import CoachedGame, PgnGame, PgnMove
from .profile import player_side
from .schemas import MoveClassification

EVENT = "Regence training"
INTERVALS = (1, 3, 7, 14, 30, 60, 120)  # days, Leitner-style boxes
SCHEDULE_TAGS = ("Due", "Interval", "Reps")
_MISTAKES = frozenset({MoveClassification.MISTAKE, MoveClassification.BLUNDER})


def pgn_date(day: datetime.date) -> str:
    return day.strftime("%Y.%m.%d")


def parse_date(text: str) -> datetime.date:
    return datetime.datetime.strptime(text, "%Y.%m.%d").date()


def exercises(
    games: Sequence[CoachedGame], player: str | None = None, *, today: datetime.date | None = None
) -> list[PgnGame]:
    """One exercise per mistake or blunder of `player` (every coached move when None), due today."""
    day = pgn_date(today or datetime.date.today())
    out: list[PgnGame] = []
    for coached in games:
        source = coached.game
        side = player_side(source, player) if player is not None else None
        if player is not None and side is None:
            continue
        for e in coached.explanations:
            if (side is not None and e.side_to_move != side) or e.classification not in _MISTAKES:
                continue
            tags = (
                ("Event", EVENT),
                ("Site", source.tag("Site") or "?"),
                ("Date", source.tag("Date") or "????.??.??"),
                ("Round", "-"),
                ("White", source.tag("White") or "?"),
                ("Black", source.tag("Black") or "?"),
                ("Result", "*"),
                ("SetUp", "1"),
                ("FEN", e.fen),
                ("PlyCount", str(len(e.best_line_san))),
                ("Mistake", e.played_san),
                ("Solution", e.best_san),
                ("Due", day),
                ("Interval", "0"),
                ("Reps", "0"),
            )
            out.append(
                PgnGame(
                    tags=tags,
                    comment=" ".join(e.summary.split()),
                    moves=tuple(PgnMove(san=s) for s in e.best_line_san),
                    result="*",
                )
            )
    return out


def _with(game: PgnGame, **values: str) -> PgnGame:
    tags = tuple((k, values.get(k, v)) for k, v in game.tags)
    return game.model_copy(update={"tags": tags})


def merge(old: Sequence[PgnGame], new: Sequence[PgnGame]) -> list[PgnGame]:
    """`old` with the exercises of `new` whose FEN it does not have yet, ordered by due date (stable)."""
    known = {g.tag("FEN") for g in old}
    merged = [*old, *(g for g in new if g.tag("FEN") not in known)]
    return sorted(merged, key=lambda g: g.tag("Due") or "")


def due(training: Sequence[PgnGame], today: datetime.date | None = None) -> list[PgnGame]:
    """The exercises due on or before `today`, in file order."""
    day = pgn_date(today or datetime.date.today())
    return [g for g in training if (g.tag("Due") or "") <= day]


def review(exercise: PgnGame, correct: bool, today: datetime.date | None = None) -> PgnGame:
    """The exercise after one answer: the next interval when correct, back to the first one when not."""
    day = today or datetime.date.today()
    current = int(exercise.tag("Interval") or "0")
    if correct:
        later = [d for d in INTERVALS if d > current]
        interval = later[0] if later else INTERVALS[-1]
    else:
        interval = INTERVALS[0]
    reps = int(exercise.tag("Reps") or "0") + 1
    return _with(
        exercise,
        Due=pgn_date(day + datetime.timedelta(days=interval)),
        Interval=str(interval),
        Reps=str(reps),
    )
