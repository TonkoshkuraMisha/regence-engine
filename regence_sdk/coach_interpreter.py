"""Turns ``analyze_move`` results (``delta_trace`` + quiet-leaf traces) into coaching (Russian or English).

Implements ARCHITECTURE.md §7: win-probability classification with tablebase and mate overrides
and a centipawn floor, root causes ranked over ``delta_trace``, and feature-diff explanations.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Literal

from .coach_texts import (
    MOVE_FORMS_RU,
    PAWN_FORMS_RU,
    PIECE_FORMS_RU,
    CoachTexts,
    Language,
    PawnWeakness,
    coach_texts,
    format_pawns,
    join_ru,
    ru_count,
    ru_plural,
)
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
__all__ = [
    "MOVE_FORMS_RU",
    "PAWN_FORMS_RU",
    "PIECE_FORMS_RU",
    "TACTICAL_TERMS",
    "CoachInterpreter",
    "Thresholds",
    "classify_move",
    "format_pawns",
    "join_ru",
    "ru_count",
    "ru_plural",
    "win_probability",
]

# Tablebase results as game outcomes: the 50-move rule turns a cursed win or a blessed loss into a draw.
TB_OUTCOME: dict[TablebaseWdl, int] = {"win": 1, "cursed_win": 0, "draw": 0, "blessed_loss": 0, "loss": -1}


def tablebase_throws_away(tb: TablebaseVerdict | None) -> bool:
    """True when the played move leads to a worse tablebase outcome than best play."""
    return tb is not None and TB_OUTCOME[tb.played] < TB_OUTCOME[tb.best]


def win_probability(cp: int) -> float:
    """Expected score (0..100) for a side-to-move centipawn score."""
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * cp)) - 1.0)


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


def _describe_material(
    texts: CoachTexts, me: Side, root: EvalTrace, bl: EvalTrace, pl: EvalTrace, b: str, p: str
) -> str:
    """Net material of the played line vs the best line, by piece type (trades cancel out)."""
    net_best, net_played = _net_counts(me, bl), _net_counts(me, pl)
    diff = {k: net_played[k] - net_best[k] for k in PIECE_VALUES}
    swing = sum(diff[k] * v for k, v in PIECE_VALUES.items())  # pawn units, negative = worse
    worse = {k: -d for k, d in diff.items() if d < 0}
    better = {k: d for k, d in diff.items() if d > 0}
    if swing >= 0:
        if pl.feature("bishop_pair", me) < bl.feature("bishop_pair", me):
            return texts.material_bishop_pair(b, p)
        return texts.material_worse_trades(b, p)
    if pl.material_balance(me) >= root.material_balance(me):
        # The played line loses nothing compared with the root: the best line simply wins more.
        return texts.material_missed_win(b, p, -swing)
    if better:
        return texts.material_bad_trade(b, p, worse, better, -swing)
    return texts.material_loss(b, p, worse)


def _mate_involved(best: Candidate, played: Candidate) -> bool:
    return best.mate is not None or played.mate is not None


class CoachInterpreter:
    """Classifies a move and explains the evaluation delta in Russian (default) or English."""

    def __init__(self, thresholds: Thresholds | None = None, *, language: Language = "ru") -> None:
        self.t = thresholds or Thresholds()
        self.language: Language = language
        self.texts: CoachTexts = coach_texts(language)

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
            summary=self._summary(self.texts, raw, cls, insights),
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
                    message=self.texts.tablebase_insight(
                        played.san, best.san, raw.tablebase.played, TB_OUTCOME[raw.tablebase.best] > 0
                    ),
                )
            )
        if best.mate is not None and best.mate > 0 and (played.mate is None or played.mate <= 0):
            out.append(
                CoachingInsight(
                    term="mate",
                    category="tactical",
                    impact_cp=impact,
                    message=self.texts.missed_mate(best.mate, best.pv_san),
                )
            )
        if played.mate is not None and played.mate < 0 and (best.mate is None or best.mate > 0):
            out.append(
                CoachingInsight(
                    term="mate",
                    category="tactical",
                    impact_cp=impact,
                    message=self.texts.allows_mate(played.san, -played.mate, played.pv_san[1:]),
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
                        self.texts,
                        term,
                        raw.side_to_move,
                        raw.root_trace,
                        raw.best_leaf_trace,
                        raw.played_leaf_trace,
                        best,
                        played,
                    ),
                )
            )
        return out

    @staticmethod
    def _describe_loss(
        texts: CoachTexts,
        term: str,
        me: Side,
        root: EvalTrace,
        bl: EvalTrace,
        pl: EvalTrace,
        best: Candidate,
        played: Candidate,
    ) -> str:
        """Explanation of a loss in ``term`` from feature differences of the quiet leaves."""
        opp = opposite(me)
        b, p = best.san, played.san

        def mine(tr: EvalTrace, name: str) -> int:
            return tr.feature(name, me)

        def theirs(tr: EvalTrace, name: str) -> int:
            return tr.feature(name, opp)

        if term == "material":
            return _describe_material(texts, me, root, bl, pl, b, p)

        if term == "threats":
            if mine(pl, "hanging_pieces") > mine(bl, "hanging_pieces"):
                return texts.threats_hanging(p, mine(pl, "hanging_pieces"))
            if mine(pl, "threatened_pieces") > mine(bl, "threatened_pieces"):
                return texts.threats_attacked_by_cheaper(p)
            if theirs(bl, "hanging_pieces") > theirs(pl, "hanging_pieces"):
                return texts.threats_missed_hanging(b, p)
            return texts.threats_generic(b, p)

        if term == "king_safety":
            if mine(pl, "king_shield") < mine(bl, "king_shield"):
                return texts.king_shield(p)
            if mine(pl, "king_open_files") > mine(bl, "king_open_files"):
                return texts.king_open_files(p)
            if mine(pl, "king_attack_units") > mine(bl, "king_attack_units"):
                return texts.king_pressure(p, mine(pl, "king_attackers"))
            if theirs(pl, "king_attack_units") < theirs(bl, "king_attack_units"):
                return texts.king_less_pressure(b, p)
            return texts.king_generic(b, p)

        if term == "pawn_structure":
            weaknesses: tuple[PawnWeakness, ...] = ("isolated_pawns", "doubled_pawns", "backward_pawns")
            for feature in weaknesses:
                if mine(pl, feature) > mine(bl, feature):
                    return texts.pawn_weakness(p, feature)
            if mine(pl, "passed_pawns") < mine(bl, "passed_pawns"):
                return texts.pawn_lost_passer(b, p)
            if theirs(pl, "passed_pawns") > theirs(bl, "passed_pawns"):
                return texts.pawn_allows_passer(p)
            if mine(pl, "connected_pawns") < mine(bl, "connected_pawns"):
                return texts.pawn_chain(p)
            return texts.pawn_generic(b, p)

        if term == "mobility":
            diff = mine(bl, "mobility") - mine(pl, "mobility")
            if diff > 0:
                return texts.mobility_cramped(b, p, diff)
            return texts.mobility_opponent(b, p)

        if term == "space_and_outposts":
            if mine(pl, "outposts") < mine(bl, "outposts"):
                return texts.outpost(b, p)
            rooks_p = mine(pl, "rook_open_files") + mine(pl, "rook_semiopen_files")
            rooks_b = mine(bl, "rook_open_files") + mine(bl, "rook_semiopen_files")
            if rooks_p < rooks_b:
                return texts.rook_open_file(b, p)
            if mine(pl, "space") < mine(bl, "space"):
                return texts.space(p)
            return texts.activity_generic(b, p)

        return texts.generic(b, p)

    # ------------------------------------------------------------------ summary
    @staticmethod
    def _summary(
        texts: CoachTexts, raw: AnalyzeMoveResult, cls: MoveClassification, insights: list[CoachingInsight]
    ) -> str:
        best, played = raw.best, raw.played
        if cls == MoveClassification.BEST:
            if played.mate is not None and played.mate > 0:
                return texts.summary_best_mate(played.san, played.mate)
            if raw.tablebase is not None:
                return texts.summary_best_tablebase(played.san, raw.tablebase.played)
            return texts.summary_best(played.san)
        if _mate_involved(best, played) or tablebase_throws_away(raw.tablebase):
            head = texts.summary_head_mate(played.san, cls)
        else:
            head = texts.summary_head(played.san, cls, raw.delta_cp, best.san)
        if insights:
            return f"{head} {insights[0].message}"
        return f"{head} {texts.summary_fallback(best.san)}"
