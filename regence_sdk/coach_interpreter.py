"""Turns ``analyze_move`` results (``delta_trace`` + quiet-leaf traces) into Russian coaching.

Implements ARCHITECTURE.md §7: win-probability classification with tablebase and mate overrides
and a centipawn floor, root causes ranked over ``delta_trace``, and feature-diff explanations.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .engine_client import EngineClient
from .schemas import (
    AnalyzeMoveResult,
    Candidate,
    CoachingInsight,
    EvalTrace,
    MoveClassification,
    MoveExplanation,
    Side,
    TablebaseVerdict,
    TablebaseWdl,
    opposite,
)

TACTICAL_TERMS = frozenset({"material", "threats"})

# Accusative forms (one / few / many) for "вы теряете ..." and "забирает ...".
PIECE_FORMS_RU: dict[str, tuple[str, str, str]] = {
    "queens": ("ферзя", "ферзя", "ферзей"),
    "rooks": ("ладью", "ладьи", "ладей"),
    "bishops": ("слона", "слона", "слонов"),
    "knights": ("коня", "коня", "коней"),
    "pawns": ("пешку", "пешки", "пешек"),
}
MOVE_FORMS_RU = ("ход", "хода", "ходов")
PAWN_FORMS_RU = ("пешку", "пешки", "пешек")

# Tablebase results as game outcomes: the 50-move rule turns a cursed win or a blessed loss into a draw.
TB_OUTCOME: dict[TablebaseWdl, int] = {"win": 1, "cursed_win": 0, "draw": 0, "blessed_loss": 0, "loss": -1}
FIFTY_MOVE_RULE_RU = "по правилу 50 ходов"


def tablebase_throws_away(tb: TablebaseVerdict | None) -> bool:
    """True when the played move leads to a worse tablebase outcome than best play."""
    return tb is not None and TB_OUTCOME[tb.played] < TB_OUTCOME[tb.best]


def _tb_result_ru(wdl: TablebaseWdl) -> str:
    """The position's tablebase result as a Russian phrase (mover's point of view)."""
    return {
        "win": "позиция выиграна",
        "cursed_win": f"это ничья {FIFTY_MOVE_RULE_RU} (выигрыш не успеть оформить)",
        "draw": "это ничья",
        "blessed_loss": f"это ничья {FIFTY_MOVE_RULE_RU} (проигрыш не успеют оформить)",
        "loss": "позиция проиграна при любом ходе",
    }[wdl]


def _tb_insight_ru(tb: TablebaseVerdict, played_san: str, best_san: str) -> str:
    before = "выиграна" if TB_OUTCOME[tb.best] > 0 else "ничейная"
    kept = "выигрыш" if TB_OUTCOME[tb.best] > 0 else "ничью"
    after = {
        "win": "позиция выиграна",
        "cursed_win": f"выигрыш уже не успеть оформить: ничья {FIFTY_MOVE_RULE_RU}",
        "draw": "ничья",
        "blessed_loss": "позиция проиграна, и спасает только правило 50 ходов: ничья",
        "loss": "проигрыш",
    }[tb.played]
    return f"По таблицам Syzygy позиция была {before}, а после {played_san} — {after}. {best_san} сохранял {kept}."


def win_probability(cp: int) -> float:
    """Expected score (0..100) for a side-to-move centipawn score."""
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * cp)) - 1.0)


def ru_plural(n: int, forms: tuple[str, str, str]) -> str:
    """Russian plural form for ``n``: (1 ход, 2 хода, 5 ходов)."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def ru_count(n: int, forms: tuple[str, str, str]) -> str:
    """``"ферзя"`` for 1, ``"2 ладьи"``, ``"5 пешек"``."""
    return forms[0] if n == 1 else f"{n} {ru_plural(n, forms)}"


def join_ru(items: list[str]) -> str:
    """``["ферзя", "коня", "пешку"]`` -> ``"ферзя, коня и пешку"``."""
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} и {items[-1]}"


def format_pawns(cp: int) -> str:
    """Centipawns as pawns with a decimal comma: 812 -> ``"8,1 пешки"``."""
    return f"{cp / 100:.1f}".replace(".", ",") + " пешки"


@dataclass(frozen=True)
class Thresholds:
    """Expected-score losses (percentage points) and centipawn limits (ARCHITECTURE.md §7)."""

    excellent_wp: float = 2.0
    inaccuracy_wp: float = 10.0
    mistake_wp: float = 20.0
    blunder_wp: float = 30.0
    mistake_floor_cp: int = 200
    missed_mate_still_winning_cp: int = 300
    insight_min_cp: int = 15
    max_term_insights: int = 3
    tactical_share: float = 0.5


def classify_move(
    *,
    is_best: bool,
    delta_cp: int,
    best: Candidate,
    played: Candidate,
    thresholds: Thresholds | None = None,
    tablebase: TablebaseVerdict | None = None,
) -> tuple[MoveClassification, float]:
    """Returns the classification and the expected-score loss in percentage points."""
    t = thresholds or Thresholds()
    wp_loss = max(0.0, win_probability(best.normalized_cp) - win_probability(played.normalized_cp))
    # A worse tablebase outcome is exact: it overrides every score-based rule.
    if tablebase_throws_away(tablebase):
        return MoveClassification.BLUNDER, wp_loss
    if is_best or delta_cp == 0:
        return MoveClassification.BEST, wp_loss
    # Mate transitions dominate centipawn reasoning.
    if played.mate is not None and played.mate < 0 and (best.mate is None or best.mate > 0):
        return MoveClassification.BLUNDER, wp_loss
    if best.mate is not None and best.mate > 0 and (played.mate is None or played.mate <= 0):
        if played.normalized_cp < t.missed_mate_still_winning_cp:
            return MoveClassification.BLUNDER, wp_loss
        return MoveClassification.MISTAKE, wp_loss

    if wp_loss >= t.blunder_wp:
        cls = MoveClassification.BLUNDER
    elif wp_loss >= t.mistake_wp:
        cls = MoveClassification.MISTAKE
    elif wp_loss >= t.inaccuracy_wp:
        cls = MoveClassification.INACCURACY
    elif wp_loss >= t.excellent_wp:
        cls = MoveClassification.GOOD
    else:
        cls = MoveClassification.EXCELLENT
    if delta_cp >= t.mistake_floor_cp and cls.severity < MoveClassification.MISTAKE.severity:
        cls = MoveClassification.MISTAKE
    return cls, wp_loss


PIECE_VALUES = {"queens": 9, "rooks": 5, "bishops": 3, "knights": 3, "pawns": 1}


def _net_counts(me: Side, tr: EvalTrace) -> dict[str, int]:
    """Per piece type: my count minus the opponent's."""
    opp = opposite(me)
    return {k: tr.feature(k, me) - tr.feature(k, opp) for k in PIECE_VALUES}


def _describe_material(me: Side, root: EvalTrace, bl: EvalTrace, pl: EvalTrace, b: str, p: str) -> str:
    """Net material of the played line vs the best line, by piece type (trades cancel out)."""
    net_best, net_played = _net_counts(me, bl), _net_counts(me, pl)
    diff = {k: net_played[k] - net_best[k] for k in PIECE_VALUES}
    swing = sum(diff[k] * v for k, v in PIECE_VALUES.items())  # pawn units, negative = worse
    worse = [ru_count(-d, PIECE_FORMS_RU[k]) for k, d in diff.items() if d < 0]
    better = [ru_count(d, PIECE_FORMS_RU[k]) for k, d in diff.items() if d > 0]
    if swing >= 0:
        if pl.feature("bishop_pair", me) < bl.feature("bishop_pair", me):
            return f"{p} лишает вас преимущества двух слонов, которое сохраняет {b}."
        return f"Размены после {p} менее выгодны для вас, чем после {b}."
    pawns = f"{-swing} {ru_plural(-swing, ('пешку', 'пешки', 'пешек'))}"
    if pl.material_balance(me) >= root.material_balance(me):
        # The played line loses nothing compared with the root: the best line simply wins more.
        return f"{p} упускает выигрыш материала: после {b} вы были бы в плюсе ещё примерно на {pawns}."
    if better:
        return (
            f"{p} ведёт к невыгодному размену: вы отдаёте {join_ru(worse)} за {join_ru(better)} — "
            f"в сумме примерно на {pawns} меньше, чем после {b}."
        )
    return f"После {p} и форсированного продолжения вы теряете {join_ru(worse)}; ход {b} этого избегает."


def _mate_involved(best: Candidate, played: Candidate) -> bool:
    return best.mate is not None or played.mate is not None


class CoachInterpreter:
    """Classifies a move and explains the evaluation delta in Russian."""

    def __init__(self, thresholds: Thresholds | None = None) -> None:
        self.t = thresholds or Thresholds()

    # ------------------------------------------------------------------ public
    async def explain_move(
        self,
        client: EngineClient,
        move: str,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        depth: int = 10,
        multipv: int = 3,
    ) -> MoveExplanation:
        raw = await client.analyze_move(move, fen, moves, depth=depth, multipv=multipv)
        return self.interpret(raw)

    def interpret(self, raw: AnalyzeMoveResult) -> MoveExplanation:
        best, played = raw.best, raw.played
        cls, wp_loss = classify_move(
            is_best=raw.is_best,
            delta_cp=raw.delta_cp,
            best=best,
            played=played,
            thresholds=self.t,
            tablebase=raw.tablebase,
        )
        deltas = dict(raw.delta_trace.terms)
        insights = [] if cls == MoveClassification.BEST else self._insights(raw, deltas)
        return MoveExplanation(
            fen=raw.fen,
            side_to_move=raw.side_to_move,
            depth=raw.depth,
            played_move=played.move,
            played_san=played.san,
            best_move=best.move,
            best_san=best.san,
            classification=cls,
            motif="tactical" if tablebase_throws_away(raw.tablebase) else self._motif(cls, deltas, best, played),
            delta_cp=raw.delta_cp,
            win_prob_loss=round(wp_loss, 2),
            played_score_cp=played.score_cp,
            best_score_cp=best.score_cp,
            played_mate=played.mate,
            best_mate=best.mate,
            term_deltas=deltas,
            insights=insights,
            summary=self._summary(raw, cls, insights),
            best_line_san=best.pv_san,
            played_line_san=played.pv_san,
        )

    # ------------------------------------------------------------------ motif
    def _motif(
        self, cls: MoveClassification, deltas: dict[str, int], best: Candidate, played: Candidate
    ) -> Literal["tactical", "positional", "none"]:
        if cls == MoveClassification.BEST:
            return "none"
        if _mate_involved(best, played):
            return "tactical"
        losses = {k: -v for k, v in deltas.items() if v < 0 and k != "tempo"}
        total = sum(losses.values())
        if total == 0:
            return "positional"
        tactical = sum(v for k, v in losses.items() if k in TACTICAL_TERMS)
        return "tactical" if tactical >= self.t.tactical_share * total else "positional"

    # ------------------------------------------------------------------ insights
    def _insights(self, raw: AnalyzeMoveResult, deltas: dict[str, int]) -> list[CoachingInsight]:
        best, played = raw.best, raw.played
        impact = played.normalized_cp - best.normalized_cp
        out: list[CoachingInsight] = []
        if raw.tablebase is not None and tablebase_throws_away(raw.tablebase):
            out.append(
                CoachingInsight(
                    term="tablebase",
                    category="tactical",
                    impact_cp=impact,
                    message=_tb_insight_ru(raw.tablebase, played.san, best.san),
                )
            )
        if best.mate is not None and best.mate > 0 and (played.mate is None or played.mate <= 0):
            out.append(
                CoachingInsight(
                    term="mate",
                    category="tactical",
                    impact_cp=impact,
                    message=f"Вы упустили форсированный мат в {best.mate} {ru_plural(best.mate, MOVE_FORMS_RU)}: "
                    f"{' '.join(best.pv_san)}.",
                )
            )
        if played.mate is not None and played.mate < 0 and (best.mate is None or best.mate > 0):
            m = -played.mate
            line = " ".join(played.pv_san[1:])
            out.append(
                CoachingInsight(
                    term="mate",
                    category="tactical",
                    impact_cp=impact,
                    message=f"После {played.san} соперник ставит мат в {m} {ru_plural(m, MOVE_FORMS_RU)}: {line}.",
                )
            )

        ranked = sorted(
            (k for k in deltas if k != "tempo" and deltas[k] <= -self.t.insight_min_cp), key=lambda k: deltas[k]
        )
        for term in ranked[: self.t.max_term_insights]:
            out.append(
                CoachingInsight(
                    term=term,
                    category="tactical" if term in TACTICAL_TERMS else "positional",
                    impact_cp=deltas[term],
                    message=self._describe_loss(
                        term, raw.side_to_move, raw.root_trace, raw.best_leaf_trace, raw.played_leaf_trace, best, played
                    ),
                )
            )
        return out

    @staticmethod
    def _describe_loss(
        term: str, me: Side, root: EvalTrace, bl: EvalTrace, pl: EvalTrace, best: Candidate, played: Candidate
    ) -> str:
        """Russian explanation of a loss in ``term`` from feature differences of the quiet leaves."""
        opp = opposite(me)
        b, p = best.san, played.san

        def mine(tr: EvalTrace, name: str) -> int:
            return tr.feature(name, me)

        def theirs(tr: EvalTrace, name: str) -> int:
            return tr.feature(name, opp)

        if term == "material":
            return _describe_material(me, root, bl, pl, b, p)

        if term == "threats":
            if mine(pl, "hanging_pieces") > mine(bl, "hanging_pieces"):
                return f"После {p} у вас незащищённых фигур под ударом: {mine(pl, 'hanging_pieces')}."
            if mine(pl, "threatened_pieces") > mine(bl, "threatened_pieces"):
                return f"После {p} ваши фигуры попадают под удар более дешёвых фигур соперника."
            if theirs(bl, "hanging_pieces") > theirs(pl, "hanging_pieces"):
                return f"{b} использовал бы незащищённые фигуры соперника, а после {p} он успевает их укрепить."
            return f"{p} даёт сопернику больше угроз, чем {b}."

        if term == "king_safety":
            if mine(pl, "king_shield") < mine(bl, "king_shield"):
                return f"{p} ослабляет пешечное прикрытие вашего короля."
            if mine(pl, "king_open_files") > mine(bl, "king_open_files"):
                return f"{p} открывает линии перед вашим королём."
            if mine(pl, "king_attack_units") > mine(bl, "king_attack_units"):
                return (
                    f"После {p} фигуры соперника усиливают давление на вашего короля "
                    f"(атакующих фигур: {mine(pl, 'king_attackers')})."
                )
            if theirs(pl, "king_attack_units") < theirs(bl, "king_attack_units"):
                return f"{p} ослабляет давление на короля соперника, которое сохраняет {b}."
            return f"После {p} ваш король в меньшей безопасности, чем после {b}."

        if term == "pawn_structure":
            for feature, text in (
                ("isolated_pawns", "изолированную пешку"),
                ("doubled_pawns", "сдвоенные пешки"),
                ("backward_pawns", "отсталую пешку"),
            ):
                if mine(pl, feature) > mine(bl, feature):
                    return f"{p} создаёт в вашем лагере {text}."
            if mine(pl, "passed_pawns") < mine(bl, "passed_pawns"):
                return f"{p} теряет проходную пешку, которую сохраняет {b}."
            if theirs(pl, "passed_pawns") > theirs(bl, "passed_pawns"):
                return f"{p} позволяет сопернику получить проходную пешку."
            if mine(pl, "connected_pawns") < mine(bl, "connected_pawns"):
                return f"{p} ослабляет вашу пешечную цепь."
            return f"После {p} ваша пешечная структура хуже, чем после {b}."

        if term == "mobility":
            diff = mine(bl, "mobility") - mine(pl, "mobility")
            if diff > 0:
                return f"{p} сковывает ваши фигуры: доступных полей на {diff} меньше, чем после {b}."
            return f"{p} даёт фигурам соперника больше свободы, чем {b}."

        if term == "space_and_outposts":
            if mine(pl, "outposts") < mine(bl, "outposts"):
                return f"{b} занимает сильный форпост, а {p} — нет."
            rooks_p = mine(pl, "rook_open_files") + mine(pl, "rook_semiopen_files")
            rooks_b = mine(bl, "rook_open_files") + mine(bl, "rook_semiopen_files")
            if rooks_p < rooks_b:
                return f"{b} выводит ладью на открытую линию, а после {p} она остаётся пассивной."
            if mine(pl, "space") < mine(bl, "space"):
                return f"{p} уступает сопернику пространство в центре."
            return f"{p} уступает ходу {b} в активности и пространстве."

        return f"{p} ухудшает расстановку фигур и пешек по сравнению с {b}."

    # ------------------------------------------------------------------ summary
    @staticmethod
    def _summary(raw: AnalyzeMoveResult, cls: MoveClassification, insights: list[CoachingInsight]) -> str:
        best, played = raw.best, raw.played
        if cls == MoveClassification.BEST:
            if played.mate is not None and played.mate > 0:
                m = played.mate
                return f"{played.san} — лучший ход: он ведёт к мату в {m} {ru_plural(m, MOVE_FORMS_RU)}."
            if raw.tablebase is not None:
                return f"{played.san} — лучший ход: по таблицам Syzygy {_tb_result_ru(raw.tablebase.played)}."
            return f"{played.san} — лучший ход."
        if _mate_involved(best, played) or tablebase_throws_away(raw.tablebase):
            head = f"{played.san} — {cls.label_ru}."
        else:
            head = f"{played.san} — {cls.label_ru}: на {format_pawns(raw.delta_cp)} слабее, чем {best.san}."
        if insights:
            return f"{head} {insights[0].message}"
        return f"{head} Ход {best.san} сохраняет лучшую позицию."
