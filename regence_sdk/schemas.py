"""Pydantic v2 models mirroring the engine's JSON protocol and SDK outputs."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TERM_NAMES: tuple[str, ...] = (
    "material",
    "psqt",
    "pawn_structure",
    "mobility",
    "king_safety",
    "threats",
    "space_and_outposts",
    "tempo",
)

# UCI option names for each personality weight (see core/src/uci_ext.cpp).
TERM_OPTION_NAMES: dict[str, str] = {
    "material": "W_Material",
    "psqt": "W_PSQT",
    "pawn_structure": "W_PawnStructure",
    "mobility": "W_Mobility",
    "king_safety": "W_KingSafety",
    "threats": "W_Threats",
    "space_and_outposts": "W_Space",
    "tempo": "W_Tempo",
}

Side = Literal["white", "black"]


def opposite(side: Side) -> Side:
    return "black" if side == "white" else "white"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---------------------------------------------------------------------------
# Static evaluation trace
# ---------------------------------------------------------------------------
class PhaseScore(_Model):
    mg: int
    eg: int


class TermBreakdown(_Model):
    white: PhaseScore
    black: PhaseScore
    cp: int = Field(description="Final white-POV tapered contribution in centipawns")


class EvalTrace(_Model):
    """Exact decomposition of a static evaluation: ``total == sum(term.cp)``."""

    fen: str
    side_to_move: Side
    phase: int = Field(ge=0, le=24)
    total: int = Field(description="White-POV evaluation in centipawns")
    total_stm: int = Field(description="Side-to-move-POV evaluation in centipawns")
    terms: dict[str, TermBreakdown]
    features: dict[Side, dict[str, int]]

    @field_validator("terms")
    @classmethod
    def _all_terms_present(cls, v: dict[str, TermBreakdown]) -> dict[str, TermBreakdown]:
        missing = set(TERM_NAMES) - set(v)
        if missing:
            raise ValueError(f"trace is missing terms: {sorted(missing)}")
        return v

    def term_cp(self, term: str, perspective: Side = "white") -> int:
        cp = self.terms[term].cp
        return cp if perspective == "white" else -cp

    def total_for(self, perspective: Side) -> int:
        return self.total if perspective == "white" else -self.total

    def feature(self, name: str, side: Side) -> int:
        return self.features[side][name]

    def material_balance(self, perspective: Side) -> int:
        """Material balance in pawn units (P=1, N=B=3, R=5, Q=9) for ``perspective``."""
        values = {"pawns": 1, "knights": 3, "bishops": 3, "rooks": 5, "queens": 9}

        def total(side: Side) -> int:
            return sum(self.features[side][k] * v for k, v in values.items())

        return total(perspective) - total(opposite(perspective))


# ---------------------------------------------------------------------------
# Search / analysis
# ---------------------------------------------------------------------------
class Complexity(_Model):
    legal_moves: int
    captures: int
    checks: int
    in_check: bool
    hanging: int
    king_attack_units: int = Field(ge=0, description="Max king attack units over both colours (kappa)")
    best_gap_cp: int | None
    score: float = Field(ge=0.0, le=1.0)


class Candidate(_Model):
    move: str
    san: str
    score_cp: int = Field(description="Side-to-move POV; mates map to +-(10000 - moves)")
    mate: int | None = None
    normalized_cp: int = Field(description="Bounded score used by the Boltzmann sampler")
    depth: int
    pv: list[str]
    pv_san: list[str]
    static_trace: EvalTrace | None = None
    leaf_trace: EvalTrace | None = None


class Analysis(_Model):
    fen: str
    side_to_move: Side
    personality: str
    depth: int
    seldepth: int
    nodes: int
    time_ms: int
    complexity: Complexity
    root_trace: EvalTrace
    candidates: list[Candidate]

    @property
    def best(self) -> Candidate:
        if not self.candidates:
            raise ValueError("position has no legal moves")
        return self.candidates[0]


class EngineExplain(_Model):
    fen: str
    side_to_move: Side
    depth: int
    legal_moves: int
    is_best: bool
    delta_cp: int
    root_trace: EvalTrace
    best: Candidate
    user: Candidate


class DeltaTrace(_Model):
    """Per-domain loss of the played move vs the best move, from the mover's point of view.

    ``terms[d] = sigma * (played_leaf.terms[d].cp - best_leaf.terms[d].cp)``; negative means worse.
    """

    perspective: Side
    total: int
    terms: dict[str, int]

    @field_validator("terms")
    @classmethod
    def _exact_terms(cls, v: dict[str, int]) -> dict[str, int]:
        if set(v) != set(TERM_NAMES):
            raise ValueError(f"delta_trace terms must be exactly {list(TERM_NAMES)}, got {sorted(v)}")
        return v


# Tactical motifs (ARCHITECTURE.md §6.7), in the order of the spec table.
MOTIF_NAMES: tuple[str, ...] = (
    "hanging_piece",
    "fork",
    "pin",
    "skewer",
    "discovered_attack",
    "discovered_check",
    "double_check",
    "removal_of_defender",
    "deflection",
    "attraction",
    "trapped_piece",
    "mate",
    "back_rank_mate",
    "smothered_mate",
    "intermezzo",
    "x_ray",
    "overloaded_defender",
)
MotifName = Literal[
    "hanging_piece",
    "fork",
    "pin",
    "skewer",
    "discovered_attack",
    "discovered_check",
    "double_check",
    "removal_of_defender",
    "deflection",
    "attraction",
    "trapped_piece",
    "mate",
    "back_rank_mate",
    "smothered_mate",
    "intermezzo",
    "x_ray",
    "overloaded_defender",
]


class Motif(_Model):
    """A tactical motif at one ply of a line (ARCHITECTURE.md §6.7)."""

    motif: MotifName
    ply: int = Field(ge=0, description="Index of the move in the line")
    side: Side = Field(description="The side that made that move")
    move: str
    san: str
    squares: list[str] = Field(description="The squares of the motif, as listed per motif in §6.7")
    pieces: list[str | None] = Field(
        description="FEN letter of the piece on each square after the move (the captured one where the move took)"
    )


class MotifLines(_Model):
    best: list[Motif]
    played: list[Motif]


class MotifsResult(_Model):
    """``motifs``: the motifs of a line played from the current position (ARCHITECTURE.md §6.2, §6.7)."""

    fen: str
    moves: list[str]
    quiet_moves: list[str] = Field(description="The quiescence extension (only with quiet=True); plies continue here")
    motifs: list[Motif]


class Threat(_Model):
    """The opponent's best line if the mover could pass (ARCHITECTURE.md §6.4, M16)."""

    move: str
    san: str
    score_cp: int = Field(description="Opponent POV")
    mate: int | None
    gain_cp: int = Field(description="How much worse a pass is than the best move, normalized centipawns")
    pv: list[str]
    motifs: list[Motif] = Field(description="Motifs of the threat line from the null-move position (ply 0 = move)")


TablebaseWdl = Literal["win", "cursed_win", "draw", "blessed_loss", "loss"]


class TablebaseVerdict(_Model):
    """Syzygy result of the root with best play and after the played move, mover's POV (ARCHITECTURE.md §6.4)."""

    pieces: int = Field(ge=2, le=7)
    best: TablebaseWdl
    played: TablebaseWdl


class AnalyzeMoveResult(_Model):
    """Reply to ``analyze_move`` (ARCHITECTURE.md §6.4)."""

    fen: str
    side_to_move: Side
    move: str
    depth: int = Field(ge=0)
    multipv: int = Field(ge=1)
    legal_moves: int = Field(ge=1)
    nodes: int = Field(ge=0)
    time_ms: int = Field(ge=0)
    is_best: bool
    delta_cp: int = Field(ge=0)
    best: Candidate
    played: Candidate
    candidates: list[Candidate]
    complexity: Complexity
    root_trace: EvalTrace
    best_leaf_trace: EvalTrace
    played_leaf_trace: EvalTrace
    delta_trace: DeltaTrace
    motifs: MotifLines | None = Field(default=None, description="Protocol 1.2; None from older engines")
    threat: Threat | None = Field(default=None, description="Protocol 1.2; None in check or from older engines")
    tablebase: TablebaseVerdict | None = Field(
        default=None, description="Protocol 1.3; None outside the loaded tables or from older engines"
    )


class BotSettings(_Model):
    enabled: bool
    target_elo: int = Field(ge=400, le=3200)
    temperature: int = Field(ge=0, le=1000)
    multipv: int = Field(ge=1, le=32)
    seed: int = Field(ge=0, le=2_147_483_647)


class PersonalityEcho(_Model):
    """Full effective personality echoed by ``set_personality`` (ARCHITECTURE.md §6.5)."""

    name: str = Field(min_length=1, max_length=64)
    weights: dict[str, int]
    ks_own: int = Field(ge=0, le=400)
    ks_enemy: int = Field(ge=0, le=400)
    contempt: int = Field(ge=-500, le=500)
    bot: BotSettings

    @field_validator("weights")
    @classmethod
    def _all_weights(cls, v: dict[str, int]) -> dict[str, int]:
        if set(v) != set(TERM_NAMES):
            raise ValueError(f"weights must contain exactly {list(TERM_NAMES)}, got {sorted(v)}")
        for term, w in v.items():
            if not 0 <= w <= 400:
                raise ValueError(f"weight for {term} must be in [0, 400], got {w}")
        return v


class BenchResult(_Model):
    """Reply to ``bench``: ``nodes`` is the engine's deterministic search signature."""

    depth: int = Field(ge=1, le=20)
    positions: int = Field(ge=1)
    nodes: int = Field(ge=0)
    time_ms: int = Field(ge=0)
    nps: int = Field(ge=0)
    per_position: list[int]


class InfoLine(_Model):
    depth: int
    seldepth: int | None = None
    multipv: int = 1
    score_cp: int | None = None
    mate: int | None = None
    nodes: int | None = None
    nps: int | None = None
    tbhits: int | None = Field(default=None, description="Tablebase probes; present only while tables are loaded")
    time_ms: int | None = None
    pv: list[str] = Field(default_factory=list)


class BestMove(_Model):
    move: str
    ponder: str | None = None
    info: list[InfoLine] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list, description="'info string' lines emitted during search")


class PerftResult(_Model):
    depth: int
    nodes: int
    time_ms: int
    nps: int
    moves: dict[str, int] | None = None


# ---------------------------------------------------------------------------
# Coaching
# ---------------------------------------------------------------------------
class EvalParamGroup(_Model):
    name: str
    offset: int = Field(ge=0)
    size: int = Field(gt=0)


class EvalParameters(_Model):
    """``eval_params``: the active tunable evaluation parameters (ARCHITECTURE §10.2)."""

    groups: list[EvalParamGroup]
    mg: list[int]
    eg: list[int]


class EvalCoeffs(_Model):
    """``eval_coeffs``: coefficients of every parameter in one evaluation (ARCHITECTURE §10.2)."""

    phase: int = Field(ge=0, le=24)
    total: int = Field(description="Neutral White-POV evaluation (eval_json total)")
    fixed: PhaseScore = Field(description="Non-tunable king danger, White minus Black, untapered")
    coeffs: list[tuple[int, int]] = Field(description="(index, count) pairs with count != 0, by index")


GameOutcome = Literal["checkmate", "stalemate", "insufficient_material", "fifty_moves", "threefold_repetition"]


class ReplayPly(_Model):
    uci: str
    san: str
    fen: str = Field(description="Position after the move")
    check: bool = Field(description="The side to move is in check after the move")
    quiet: bool | None = Field(
        default=None, description="Not in check and no capture beats standing pat (only with quiet=True)"
    )


class ReplayResult(_Model):
    """``replay``: a game turned into positions (ARCHITECTURE §6.2)."""

    fen: str = Field(description="Start position")
    plies: list[ReplayPly]
    outcome: GameOutcome | None


class BookMove(_Model):
    move: str
    san: str
    count: int = Field(ge=1)


class BookResult(_Model):
    """``book``: the human book moves of the current position for one rating band (ARCHITECTURE §5.6, §6.2)."""

    loaded: bool
    band: int | None = Field(description="Lower bound of the band; None without a book")
    total: int = Field(ge=0)
    moves: list[BookMove]


class MoveClassification(StrEnum):
    BEST = "best"
    EXCELLENT = "excellent"
    GOOD = "good"
    INACCURACY = "inaccuracy"
    MISTAKE = "mistake"
    BLUNDER = "blunder"

    @property
    def severity(self) -> int:
        return list(MoveClassification).index(self)

    @property
    def label_ru(self) -> str:
        return _CLASSIFICATION_RU[self]


_CLASSIFICATION_RU: dict[MoveClassification, str] = {
    MoveClassification.BEST: "лучший ход",
    MoveClassification.EXCELLENT: "отличный ход",
    MoveClassification.GOOD: "хороший ход",
    MoveClassification.INACCURACY: "неточность",
    MoveClassification.MISTAKE: "ошибка",
    MoveClassification.BLUNDER: "грубая ошибка",
}


class CoachingInsight(_Model):
    term: str = Field(description="Evaluation domain, or 'mate' for forced-mate insights")
    category: Literal["tactical", "positional"]
    impact_cp: int = Field(description="Mover-POV effect vs. the best line (negative = worse)")
    message: str = Field(description="Russian explanation")


class TypicalMove(_Model):
    """How players of the player's rating band chose in this position (human book, ARCHITECTURE §7, M18)."""

    band: int = Field(description="Lower bound of the player's band (Lichess rating)")
    games: int = Field(ge=1, description="Games of that band in the book for this position")
    share: int = Field(ge=0, le=100, description="Percent of them that played the move")
    strong_band: int | None = Field(description="Lower bound of the top band, when it is another band")
    strong_move: str | None = None
    strong_san: str | None = None
    strong_share: int | None = Field(default=None, ge=0, le=100)
    message: str


class TacticInsight(_Model):
    """A tactical motif the coach names (ARCHITECTURE.md §7, M16)."""

    motif: MotifName | None = Field(description="None for an ignored threat without a named motif")
    kind: Literal["threat", "allowed", "missed"] = Field(
        description="an ignored threat, a motif the played move allowed, or one the best move had"
    )
    ply: int = Field(ge=0, description="Ply of the motif in its line (played line for allowed, best for missed)")
    move: str
    san: str
    squares: list[str]
    pieces: list[str | None]
    message: str


class MoveExplanation(_Model):
    """Coaching verdict for one move (ARCHITECTURE.md §7); all text is in Russian."""

    fen: str
    side_to_move: Side
    depth: int
    played_move: str
    played_san: str
    best_move: str
    best_san: str
    classification: MoveClassification
    motif: Literal["tactical", "positional", "none"]
    delta_cp: int = Field(ge=0)
    win_prob_loss: float = Field(ge=0, description="Expected-score loss in percentage points")
    played_score_cp: int
    best_score_cp: int
    played_mate: int | None
    best_mate: int | None
    term_deltas: dict[str, int] = Field(description="delta_trace.terms: mover POV, played leaf - best leaf")
    insights: list[CoachingInsight]
    tactics: list[TacticInsight] = Field(default_factory=list, description="M16 motifs, allowed first")
    typical: TypicalMove | None = Field(default=None, description="M18: the choice of the player's band")
    summary: str
    best_line_san: list[str]
    played_line_san: list[str]


# ---------------------------------------------------------------------------
# Bots
# ---------------------------------------------------------------------------
class TimeModel(_Model):
    base_seconds: float = Field(default=6.0, gt=0)
    complexity_factor: float = Field(default=1.6, ge=0)
    variance: float = Field(default=0.35, ge=0, description="Sigma of the log-normal noise")
    min_seconds: float = Field(default=0.3, gt=0)


class BotProfile(_Model):
    name: str = Field(pattern=r"^[!-~]{1,64}$", description="Engine personality name: printable ASCII, no spaces")
    display_name: str
    description: str
    weights: dict[str, int] = Field(default_factory=lambda: {t: 100 for t in TERM_NAMES})
    aggression: int = Field(default=100, ge=0, le=400)
    caution: int = Field(default=100, ge=0, le=400)
    contempt: int = Field(default=0, ge=-500, le=500)
    target_elo: int = Field(default=2600, ge=400, le=3200)
    base_temperature: float = Field(default=10.0, ge=0, description="Centipawns at 2600 Elo, zero complexity")
    multipv: int = Field(default=6, ge=1, le=32)
    depth: int = Field(default=8, ge=1, le=64)
    movetime_ms: int | None = Field(default=None, ge=1)
    time_model: TimeModel = Field(default_factory=TimeModel)
    book: bool = Field(default=True, description="Open from the human book of target_elo when one is loaded")

    @field_validator("weights")
    @classmethod
    def _validate_weights(cls, v: dict[str, int]) -> dict[str, int]:
        unknown = set(v) - set(TERM_NAMES)
        if unknown:
            raise ValueError(f"unknown evaluation terms: {sorted(unknown)}")
        for term, w in v.items():
            if not 0 <= w <= 400:
                raise ValueError(f"weight for {term} must be in [0, 400], got {w}")
        return {t: v.get(t, 100) for t in TERM_NAMES}

    def to_personality(self) -> dict[str, Any]:
        """``set_personality`` document (ARCHITECTURE.md §6.5). Engine-side bot mode stays off:
        sampling is done by :class:`regence_sdk.bot_selector.BotSelector`."""
        return {
            "name": self.name,
            "weights": dict(self.weights),
            "ks_own": self.caution,
            "ks_enemy": self.aggression,
            "contempt": self.contempt,
            "bot": {"enabled": False},
        }


class CandidateProbability(_Model):
    move: str
    san: str
    normalized_cp: int
    probability: float


class BotDecision(_Model):
    profile: str
    move: str
    san: str
    probability: float
    temperature: float
    complexity: float
    blunder_cap: float
    think_time_s: float
    candidates: list[CandidateProbability]
    analysis: Analysis | None = Field(description="The search behind a searched move; None for a book move")
    source: Literal["search", "book"] = "search"
