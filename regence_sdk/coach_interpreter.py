"""Turns ``analyze_move`` results (``delta_trace`` + quiet-leaf traces) into coaching (English or Ukrainian).

Implements ARCHITECTURE.md §7: win-probability classification with tablebase and mate overrides
and a centipawn floor, root causes ranked over ``delta_trace``, and feature-diff explanations.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Literal

from .coach_texts import (
    MOVE_FORMS_UK,
    PAWN_FORMS_UK,
    PIECE_FORMS_UK,
    CoachTexts,
    Language,
    PawnWeakness,
    PieceName,
    TacticKind,
    coach_texts,
    format_pawns_uk,
    join_uk,
    uk_count,
    uk_plural,
)
from .engine_client import EngineClient
from .schemas import (
    MOTIF_NAMES,
    AnalyzeMoveResult,
    BookResult,
    Candidate,
    CoachingInsight,
    EvalTrace,
    Motif,
    MoveClassification,
    MoveExplanation,
    Side,
    TablebaseVerdict,
    TablebaseWdl,
    TacticInsight,
    TypicalMove,
    opposite,
)

TACTICAL_TERMS = frozenset({"material", "threats"})
# The motifs the coach names (ARCHITECTURE §7): precision against the Lichess tags at least 50 % (§11.4).
COACH_MOTIFS = frozenset(
    {
        "hanging_piece",
        "fork",
        "pin",
        "skewer",
        "discovered_attack",
        "discovered_check",
        "double_check",
        "deflection",
        "attraction",
        "trapped_piece",
        "back_rank_mate",
        "smothered_mate",
        "intermezzo",
        "x_ray",
        "overloaded_defender",
    }
)
MATE_PATTERNS = frozenset({"back_rank_mate", "smothered_mate"})
_PIECE_NAMES: dict[str, PieceName] = {
    "k": "king",
    "q": "queen",
    "r": "rook",
    "b": "bishop",
    "n": "knight",
    "p": "pawn",
}


def _piece(letter: str | None) -> PieceName:
    return _PIECE_NAMES.get(letter.lower(), "piece") if letter else "piece"


# Within one ply the more specific motif is named: a double or discovered check is also a discovered attack, an
# overloaded defender also a deflection.
_SPECIFIC_FIRST = ("double_check", "discovered_check", "overloaded_defender")


def _rank(m: Motif) -> tuple[int, int, int, int]:
    specific = _SPECIFIC_FIRST.index(m.motif) if m.motif in _SPECIFIC_FIRST else len(_SPECIFIC_FIRST)
    return (0 if m.motif in MATE_PATTERNS else 1, m.ply, specific, MOTIF_NAMES.index(m.motif))


def _first(motifs: Iterable[Motif], keep: Callable[[Motif], bool]) -> Motif | None:
    """The motif the coach names (ARCHITECTURE §7): a mate pattern first, then by ply and specificity."""
    chosen = [m for m in motifs if m.motif in COACH_MOTIFS and keep(m)]
    return min(chosen, key=_rank, default=None)


__all__ = [
    "COACH_DEPTH",
    "MOVE_FORMS_UK",
    "PAWN_FORMS_UK",
    "PIECE_FORMS_UK",
    "TACTICAL_TERMS",
    "CoachInterpreter",
    "Level",
    "Thresholds",
    "classify_move",
    "format_pawns_uk",
    "join_uk",
    "level_of",
    "uk_count",
    "uk_plural",
    "win_probability",
]

# Tablebase results as game outcomes: the 50-move rule turns a cursed win or a blessed loss into a draw.
TB_OUTCOME: dict[TablebaseWdl, int] = {"win": 1, "cursed_win": 0, "draw": 0, "blessed_loss": 0, "loss": -1}


def tablebase_throws_away(tb: TablebaseVerdict | None) -> bool:
    """True when the played move leads to a worse tablebase outcome than best play."""
    return tb is not None and TB_OUTCOME[tb.played] < TB_OUTCOME[tb.best]


COACH_DEPTH = 12  # default search depth of every coaching entry point (ARCHITECTURE §11.2, TODOME 11)
TOP_BAND_ELO = 2900  # a rating in the top band of the human book: what strong players play (§7, M18)


Level = Literal["beginner", "club", "advanced"]
# Domain causes listed per player level (ARCHITECTURE §7); beginners get one cause in all, in plain words.
DOMAIN_CAUSES: dict[Level, int] = {"beginner": 1, "club": 2, "advanced": 3}


def level_of(player_elo: int | None) -> Level:
    """The coaching level of a player rating: below 1200 beginner, below 1800 club, else (or unknown) advanced."""
    if player_elo is None or player_elo >= 1800:
        return "advanced"
    return "club" if player_elo >= 1200 else "beginner"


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
    threat_min_cp: int = 100  # an ignored threat is named when a pass is at least this much worse (M16)
    typical_min_games: int = 30  # a band's share is stated only from this many book games (M18)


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
    texts: CoachTexts, me: Side, root: EvalTrace, bl: EvalTrace, pl: EvalTrace, b: str, p: str, *, simple: bool
) -> str:
    """Net material of the played line vs the best line, by piece type (trades cancel out)."""
    net_best, net_played = _net_counts(me, bl), _net_counts(me, pl)
    diff = {k: net_played[k] - net_best[k] for k in PIECE_VALUES}
    swing = sum(diff[k] * v for k, v in PIECE_VALUES.items())  # pawn units, negative = worse
    worse = {k: -d for k, d in diff.items() if d < 0}
    better = {k: d for k, d in diff.items() if d > 0}
    if swing >= 0:
        if simple:
            return texts.simple_activity(b)
        if pl.feature("bishop_pair", me) < bl.feature("bishop_pair", me):
            return texts.material_bishop_pair(b, p)
        return texts.material_worse_trades(b, p)
    if pl.material_balance(me) >= root.material_balance(me):
        # The played line loses nothing compared with the root: the best line simply wins more.
        return texts.simple_missed_material(b) if simple else texts.material_missed_win(b, p, -swing)
    if better:
        return texts.simple_bad_trade() if simple else texts.material_bad_trade(b, p, worse, better, -swing)
    return texts.simple_lose_material(worse) if simple else texts.material_loss(b, p, worse)


def _mate_involved(best: Candidate, played: Candidate) -> bool:
    return best.mate is not None or played.mate is not None


class CoachInterpreter:
    """Classifies a move and explains the evaluation delta in English (default) or Ukrainian."""

    def __init__(
        self, thresholds: Thresholds | None = None, *, language: Language = "en", player_elo: int | None = None
    ) -> None:
        self.t = thresholds or Thresholds()
        self.language: Language = language
        self.texts: CoachTexts = coach_texts(language)
        # The level changes how many causes are listed and in which words, never the judgement (§7).
        self.player_elo = player_elo
        self.level: Level = level_of(player_elo)

    # ------------------------------------------------------------------ public
    async def explain_move(
        self,
        client: EngineClient,
        move: str,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        depth: int = COACH_DEPTH,
        multipv: int = 3,
    ) -> MoveExplanation:
        moves = list(moves) if moves is not None else None
        raw = await client.analyze_move(move, fen, moves, depth=depth, multipv=multipv)
        explanation = self.interpret(raw)
        if self.player_elo is None:
            return explanation
        own = await client.book(fen, moves, elo=self.player_elo)
        strong = await client.book(fen, moves, elo=TOP_BAND_ELO)
        typical = self.typical(raw.played.move, own, strong)
        if typical is None:
            return explanation
        summary = f"{explanation.summary} {typical.message}"
        return explanation.model_copy(update={"typical": typical, "summary": summary})

    def typical(self, played: str, own: BookResult, strong: BookResult) -> TypicalMove | None:
        """How the player's band chose here, and the top band's favourite (§7); None below typical_min_games."""
        if not own.loaded or own.band is None or own.total < self.t.typical_min_games:
            return None
        count = next((m.count for m in own.moves if m.move == played), 0)
        share = round(100 * count / own.total)
        parts = [self.texts.typical_share(share) if share > 0 else self.texts.typical_rare()]
        top = strong.moves[0] if strong.moves else None
        other_band = strong.loaded and strong.band is not None and strong.band != own.band
        strong_band = strong.band if other_band else None
        strong_move = strong_san = strong_share = None
        if other_band and top is not None and strong.total >= self.t.typical_min_games and strong.band is not None:
            strong_move, strong_san = top.move, top.san
            strong_share = round(100 * top.count / strong.total)
            parts.append(self.texts.typical_strong(strong.band, top.san, strong_share, same=top.move == played))
        return TypicalMove(
            band=own.band,
            games=own.total,
            share=share,
            strong_band=strong_band,
            strong_move=strong_move,
            strong_san=strong_san,
            strong_share=strong_share,
            message=" ".join(parts),
        )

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
        # A best or excellent move gets no causes: within 2 points of expected score they would only nit-pick.
        no_causes = cls in (MoveClassification.BEST, MoveClassification.EXCELLENT)
        insights = [] if no_causes else self._insights(raw, deltas)
        tactics = self._tactics(raw, cls)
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
            tactics=tactics,
            summary=self._summary(self.texts, raw, cls, insights, tactics),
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

    # ------------------------------------------------------------------ tactics
    def _tactics(self, raw: AnalyzeMoveResult, cls: MoveClassification) -> list[TacticInsight]:
        if raw.motifs is None or cls.severity < MoveClassification.INACCURACY.severity:
            return []
        mover = raw.side_to_move
        out: list[TacticInsight] = []
        threat = self._ignored_threat(raw)
        if threat is not None:
            out.append(threat)
        allowed = _first(raw.motifs.played, lambda m: m.side != mover and (m.ply in (1, 3) or m.motif in MATE_PATTERNS))
        if allowed is not None and not (threat is not None and allowed.ply == 1 and allowed.move == threat.move):
            out.append(self._tactic(allowed, "allowed", raw.played))
        own = {m.motif for m in raw.motifs.played if m.side == mover}
        missed = _first(
            raw.motifs.best,
            lambda m: m.side == mover and (m.ply in (0, 2) or m.motif in MATE_PATTERNS) and m.motif not in own,
        )
        if missed is not None:
            out.append(self._tactic(missed, "missed", raw.best))
        return out

    def _ignored_threat(self, raw: AnalyzeMoveResult) -> TacticInsight | None:
        """The threat of the root when the played line lets the opponent carry it out at once (§7)."""
        t = raw.threat
        reply = raw.played.pv[1] if len(raw.played.pv) > 1 else None
        if t is None or t.gain_cp < self.t.threat_min_cp or reply != t.move:
            return None
        mover = raw.side_to_move
        motif = _first(t.motifs, lambda m: m.side != mover and (m.ply == 0 or m.motif in MATE_PATTERNS))
        return TacticInsight(
            motif=motif.motif if motif else None,
            kind="threat",
            ply=1,
            move=t.move,
            san=t.san,
            squares=motif.squares if motif else [],
            pieces=motif.pieces if motif else [],
            message=self.texts.threat_ignored(t.san, motif.motif if motif else None),
        )

    def _tactic(self, m: Motif, kind: TacticKind, line: Candidate) -> TacticInsight:
        return TacticInsight(
            motif=m.motif,
            kind=kind,
            ply=m.ply,
            move=m.move,
            san=m.san,
            squares=m.squares,
            pieces=m.pieces,
            message=self._tactic_message(m, kind, line),
        )

    def _tactic_message(self, m: Motif, kind: TacticKind, line: Candidate) -> str:
        t, sq, pc = self.texts, m.squares, [_piece(p) for p in m.pieces]
        if m.motif == "hanging_piece":
            return t.tactic_hanging(kind, m.san, pc[0], sq[0])
        if m.motif == "fork":
            return t.tactic_fork(kind, m.san, pc[0], list(zip(pc[1:], sq[1:], strict=True)))
        if m.motif == "pin":
            return t.tactic_pin(kind, m.san, (pc[0], sq[0]), (pc[1], sq[1]))
        if m.motif == "skewer":
            return t.tactic_skewer(kind, m.san, (pc[1], sq[1]), (pc[2], sq[2]))
        if m.motif == "discovered_attack":
            return t.tactic_discovered(kind, m.san, (pc[0], sq[0]), (pc[1], sq[1]))
        if m.motif == "discovered_check":
            return t.tactic_discovered_check(kind, m.san)
        if m.motif == "double_check":
            return t.tactic_double_check(kind, m.san)
        if m.motif == "trapped_piece":
            return t.tactic_trapped(kind, m.san, pc[0], sq[0])
        if m.motif == "deflection":
            # The defender is the piece that answered: the SAN of the next move of the line names it.
            reply = line.pv_san[m.ply + 1] if m.ply + 1 < len(line.pv_san) else ""
            letter = reply[:1]
            defender: PieceName = (
                _PIECE_NAMES[letter.lower()] if letter and letter in "KQRBN" else "pawn" if reply else "piece"
            )
            return t.tactic_deflection(kind, m.san, defender, sq[1])
        if m.motif == "attraction":
            # The piece that took the sacrifice: the SAN of the next move of the line names it (Kxh8, Qxf7).
            reply = line.pv_san[m.ply + 1] if m.ply + 1 < len(line.pv_san) else ""
            lured: PieceName = "king" if reply.startswith("K") else "queen" if reply.startswith("Q") else "piece"
            return t.tactic_attraction(kind, m.san, sq[0], lured)
        if m.motif == "back_rank_mate":
            return t.tactic_back_rank_mate(kind, m.san)
        if m.motif == "smothered_mate":
            return t.tactic_smothered_mate(kind, m.san)
        if m.motif == "intermezzo":
            return t.tactic_intermezzo(kind, m.san, sq[1])
        if m.motif == "x_ray":
            return t.tactic_x_ray(kind, m.san, (pc[0], sq[0]), sq[1])
        if m.motif == "overloaded_defender":
            return t.tactic_overloaded(kind, m.san, (pc[0], sq[0]), sq[1], sq[2])
        raise ValueError(f"the coach does not name the motif {m.motif}")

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
        simple = self.level == "beginner"
        for term in ranked[: min(self.t.max_term_insights, DOMAIN_CAUSES[self.level])]:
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
                        simple=simple,
                    ),
                )
            )
        return out[:1] if simple else out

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
        *,
        simple: bool = False,
    ) -> str:
        """Explanation of a loss in ``term`` from feature differences of the quiet leaves (``simple``: plain words for
        beginners, the same case analysis)."""
        opp = opposite(me)
        b, p = best.san, played.san

        def mine(tr: EvalTrace, name: str) -> int:
            return tr.feature(name, me)

        def theirs(tr: EvalTrace, name: str) -> int:
            return tr.feature(name, opp)

        if term == "material":
            return _describe_material(texts, me, root, bl, pl, b, p, simple=simple)

        if term == "threats":
            if mine(pl, "hanging_pieces") > mine(bl, "hanging_pieces"):
                return texts.simple_unprotected() if simple else texts.threats_hanging(p, mine(pl, "hanging_pieces"))
            if mine(pl, "threatened_pieces") > mine(bl, "threatened_pieces"):
                return texts.simple_attacked() if simple else texts.threats_attacked_by_cheaper(p)
            if theirs(bl, "hanging_pieces") > theirs(pl, "hanging_pieces"):
                return texts.simple_missed_capture(b) if simple else texts.threats_missed_hanging(b, p)
            return texts.simple_safer(b) if simple else texts.threats_generic(b, p)

        if term == "king_safety":
            if mine(pl, "king_shield") < mine(bl, "king_shield"):
                return texts.simple_king_pawns() if simple else texts.king_shield(p)
            if mine(pl, "king_open_files") > mine(bl, "king_open_files"):
                return texts.simple_king_line() if simple else texts.king_open_files(p)
            if mine(pl, "king_attack_units") > mine(bl, "king_attack_units"):
                return texts.simple_king_attack() if simple else texts.king_pressure(p, mine(pl, "king_attackers"))
            if theirs(pl, "king_attack_units") < theirs(bl, "king_attack_units"):
                return texts.simple_king_safer(b) if simple else texts.king_less_pressure(b, p)
            return texts.simple_king_safer(b) if simple else texts.king_generic(b, p)

        if term == "pawn_structure":
            weaknesses: tuple[PawnWeakness, ...] = ("isolated_pawns", "doubled_pawns", "backward_pawns")
            for feature in weaknesses:
                if mine(pl, feature) > mine(bl, feature):
                    return texts.simple_weak_pawns() if simple else texts.pawn_weakness(p, feature)
            if mine(pl, "passed_pawns") < mine(bl, "passed_pawns"):
                return texts.simple_lose_runner() if simple else texts.pawn_lost_passer(b, p)
            if theirs(pl, "passed_pawns") > theirs(bl, "passed_pawns"):
                return texts.simple_allows_runner() if simple else texts.pawn_allows_passer(p)
            if mine(pl, "connected_pawns") < mine(bl, "connected_pawns"):
                return texts.simple_weak_pawns() if simple else texts.pawn_chain(p)
            return texts.simple_weak_pawns() if simple else texts.pawn_generic(b, p)

        if simple:  # mobility, space, outposts, open files: the pieces stand worse
            return texts.simple_activity(b)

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
        texts: CoachTexts,
        raw: AnalyzeMoveResult,
        cls: MoveClassification,
        insights: list[CoachingInsight],
        tactics: list[TacticInsight],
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
        # A thrown-away tablebase result is exact: it is the second sentence, before any tactic.
        if tactics and not _mate_involved(best, played) and not tablebase_throws_away(raw.tablebase):
            return f"{head} {tactics[0].message}"
        if insights:
            return f"{head} {insights[0].message}"
        if cls == MoveClassification.EXCELLENT:
            return head
        return f"{head} {texts.summary_fallback(best.san)}"
