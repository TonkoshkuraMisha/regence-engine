"""Report of a coached game: accuracy, mistakes and key moments per side (ARCHITECTURE §7)."""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict

from .coach_interpreter import ru_plural
from .pgn import CoachedGame
from .schemas import MoveClassification, Side

KEY_MOMENTS = 3
SIDE_RU: dict[Side, str] = {"white": "Белые", "black": "Чёрные"}
# (classification, plural forms) in the order the summary names them.
ERRORS_RU: tuple[tuple[MoveClassification, tuple[str, str, str]], ...] = (
    (MoveClassification.BLUNDER, ("грубая ошибка", "грубые ошибки", "грубых ошибок")),
    (MoveClassification.MISTAKE, ("ошибка", "ошибки", "ошибок")),
    (MoveClassification.INACCURACY, ("неточность", "неточности", "неточностей")),
)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SideReport(_Model):
    moves: int
    counts: dict[MoveClassification, int]
    acpl: int  # average centipawn loss (delta_cp)
    mean_win_prob_loss: float  # percentage points
    accuracy: float  # 0..100


class KeyMoment(_Model):
    ply: int  # index in the game's moves
    move_number: str  # "12." or "12..."
    san: str
    side: Side
    classification: MoveClassification
    win_prob_loss: float
    summary: str


class GameReport(_Model):
    white: SideReport | None
    black: SideReport | None
    key_moments: list[KeyMoment]
    summary_ru: list[str]


def move_accuracy(win_prob_loss: float) -> float:
    """Accuracy of one move from its expected-score loss in percentage points (100 for a best move)."""
    if win_prob_loss <= 0.0:
        return 100.0
    return min(100.0, max(0.0, 103.1668 * math.exp(-0.04354 * win_prob_loss) - 3.1669))


def _start(coached: CoachedGame) -> tuple[int, Side]:
    fields = (coached.game.start_fen or "").split()
    side: Side = "black" if len(fields) > 1 and fields[1] == "b" else "white"
    number = int(fields[5]) if len(fields) > 5 and fields[5].isdigit() and int(fields[5]) > 0 else 1
    return number, side


def _move_number(ply: int, first_number: int, first_side: Side) -> str:
    offset = ply + (1 if first_side == "black" else 0)  # plies since White's move of the first move number
    number = first_number + offset // 2
    return f"{number}." if offset % 2 == 0 else f"{number}..."


def _side_report(moves: list[tuple[int, Side]], coached: CoachedGame, side: Side) -> SideReport | None:
    mine = [coached.explanations[i] for i, (_, s) in enumerate(moves) if s == side]
    if not mine:
        return None
    counts = {cls: sum(1 for e in mine if e.classification == cls) for cls in MoveClassification}
    return SideReport(
        moves=len(mine),
        counts=counts,
        acpl=round(sum(e.delta_cp for e in mine) / len(mine)),
        mean_win_prob_loss=sum(e.win_prob_loss for e in mine) / len(mine),
        accuracy=sum(move_accuracy(e.win_prob_loss) for e in mine) / len(mine),
    )


def _summary_ru(side: Side, r: SideReport) -> str:
    errors = [f"{r.counts[cls]} {ru_plural(r.counts[cls], forms)}" for cls, forms in ERRORS_RU if r.counts[cls]]
    tail = ", ".join(errors) if errors else "без ошибок"
    return f"{SIDE_RU[side]}: точность {round(r.accuracy)} %, {tail}."


def game_report(coached: CoachedGame) -> GameReport:
    first_number, first_side = _start(coached)
    other: Side = "black" if first_side == "white" else "white"
    moves = [(ply, first_side if ply % 2 == 0 else other) for ply in coached.plies]
    white, black = _side_report(moves, coached, "white"), _side_report(moves, coached, "black")
    ranked = sorted(range(len(moves)), key=lambda i: (-coached.explanations[i].win_prob_loss, moves[i][0]))
    key = [
        KeyMoment(
            ply=moves[i][0],
            move_number=_move_number(moves[i][0], first_number, first_side),
            san=coached.game.moves[moves[i][0]].san,
            side=moves[i][1],
            classification=coached.explanations[i].classification,
            win_prob_loss=coached.explanations[i].win_prob_loss,
            summary=coached.explanations[i].summary,
        )
        for i in ranked[:KEY_MOMENTS]
    ]
    sides: tuple[tuple[Side, SideReport | None], ...] = (("white", white), ("black", black))
    summary = [_summary_ru(s, r) for s, r in sides if r is not None]
    return GameReport(white=white, black=black, key_moments=key, summary_ru=summary)


def report_tags(report: GameReport) -> list[tuple[str, str]]:
    """PGN tags with the accuracy and ACPL of each coached side."""
    tags: list[tuple[str, str]] = []
    for name, r in (("White", report.white), ("Black", report.black)):
        if r is not None:
            tags += [(f"{name}Accuracy", f"{r.accuracy:.1f}"), (f"{name}ACPL", str(r.acpl))]
    return tags
