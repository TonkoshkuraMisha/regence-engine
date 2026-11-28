"""Match statistics written from the formulas in ARCHITECTURE §9.3-9.4 (pentanomial model, logistic Elo).

The sampling unit is a game pair (one opening, colours reversed). A pair scores 0, 0.5, 1, 1.5 or 2
points; the statistics work with the halved pair score x in {0, 1/4, 1/2, 3/4, 1}.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum

Z95 = 1.959963984540054  # two-sided 95 % quantile of the standard normal

_PAIR_POINTS = (0.0, 0.5, 1.0, 1.5, 2.0)


def score_from_elo(elo: float) -> float:
    """Expected score of a player `elo` points stronger than the opponent."""
    return 1.0 / (1.0 + math.pow(10.0, -elo / 400.0))


def elo_from_score(score: float) -> float:
    """Logistic Elo difference that yields the expected `score` (0 < score < 1)."""
    if not 0.0 < score < 1.0:
        raise ValueError(f"score must be strictly between 0 and 1, got {score}")
    return -400.0 * math.log10(1.0 / score - 1.0)


def _score_derivative(elo: float) -> float:
    s = score_from_elo(elo)
    return math.log(10.0) / 400.0 * s * (1.0 - s)


@dataclass(frozen=True)
class Pentanomial:
    """Counts of game pairs that scored 0, 0.5, 1, 1.5 and 2 points."""

    counts: tuple[int, ...]

    def __post_init__(self) -> None:
        if len(self.counts) != 5:
            raise ValueError(f"a pentanomial needs five counts, got {len(self.counts)}")
        if any(c < 0 for c in self.counts):
            raise ValueError(f"every count must be >= 0, got {self.counts}")

    @classmethod
    def from_pair_points(cls, points: Iterable[float]) -> Pentanomial:
        counts = [0] * 5
        for p in points:
            if p not in _PAIR_POINTS:
                raise ValueError(f"pair points must be one of {_PAIR_POINTS}, got {p}")
            counts[_PAIR_POINTS.index(p)] += 1
        return cls(tuple(counts))

    def __add__(self, other: Pentanomial) -> Pentanomial:
        return Pentanomial(tuple(a + b for a, b in zip(self.counts, other.counts, strict=True)))

    @property
    def pairs(self) -> int:
        return sum(self.counts)

    @property
    def games(self) -> int:
        return 2 * self.pairs

    @property
    def mean(self) -> float:
        """Mean halved pair score, i.e. the score per game."""
        n = self.pairs
        if n == 0:
            raise ValueError("no game pairs")
        return sum(c * k / 4.0 for k, c in enumerate(self.counts)) / n

    @property
    def variance(self) -> float:
        """Population variance of the halved pair score."""
        m = self.mean
        return sum(c * (k / 4.0 - m) ** 2 for k, c in enumerate(self.counts)) / self.pairs


@dataclass(frozen=True)
class EloEstimate:
    elo: float
    lower: float
    upper: float


def _elo_or_infinity(score: float) -> float:
    if score <= 0.0:
        return -math.inf
    if score >= 1.0:
        return math.inf
    return elo_from_score(score)


def elo_interval(p: Pentanomial) -> EloEstimate:
    """Elo estimate with its 95 % interval; +-inf when the score interval reaches 0 or 1."""
    if p.pairs == 0:
        raise ValueError("no game pairs")
    m = p.mean
    half = Z95 * math.sqrt(p.variance / p.pairs)
    return EloEstimate(_elo_or_infinity(m), _elo_or_infinity(m - half), _elo_or_infinity(m + half))


def los(p: Pentanomial) -> float:
    """Likelihood of superiority: probability that the true score exceeds 0.5, normal approximation of the pairs."""
    if p.pairs == 0:
        raise ValueError("no game pairs")
    m = p.mean
    sd = math.sqrt(p.variance / p.pairs)
    if sd == 0.0:
        return 0.5 if m == 0.5 else (1.0 if m > 0.5 else 0.0)
    return 0.5 * (1.0 + math.erf((m - 0.5) / (sd * math.sqrt(2.0))))


def sprt_bounds(alpha: float, beta: float) -> tuple[float, float]:
    """LLR bounds (accept H0 at or below the first, H1 at or above the second)."""
    return math.log(beta / (1.0 - alpha)), math.log((1.0 - beta) / alpha)


def llr(p: Pentanomial, elo0: float, elo1: float) -> float:
    """Log-likelihood ratio of H1 (elo1) over H0 (elo0), normal approximation of the GSPRT.

    Zero when there are no pairs or the pair scores have no spread (no evidence either way).
    """
    if elo0 >= elo1:
        raise ValueError(f"elo0 must be below elo1, got [{elo0}, {elo1}]")
    if p.pairs == 0:
        return 0.0
    var = p.variance
    if var == 0.0:
        return 0.0
    s0, s1 = score_from_elo(elo0), score_from_elo(elo1)
    return p.pairs * (s1 - s0) * (2.0 * p.mean - s0 - s1) / (2.0 * var)


class Verdict(Enum):
    H0 = "H0"  # LLR reached the lower bound: accept elo0
    H1 = "H1"  # LLR reached the upper bound: accept elo1
    CONTINUE = "continue"


def verdict(value: float, bounds: tuple[float, float]) -> Verdict:
    lower, upper = bounds
    if value >= upper:
        return Verdict.H1
    if value <= lower:
        return Verdict.H0
    return Verdict.CONTINUE


@dataclass(frozen=True)
class AnchorResult:
    name: str
    rating: float
    uncertainty: float  # one standard deviation of the anchor's published rating
    result: Pentanomial  # from the measured engine's point of view


@dataclass(frozen=True)
class RatingFit:
    rating: float
    sigma_stat: float
    sigma_anchor: float
    sigma_total: float
    lower: float
    upper: float
    flagged: tuple[str, ...]  # anchors where the score is outside [0.1, 0.9]


def fit_rating(anchors: Sequence[AnchorResult]) -> RatingFit:
    """Rating on the anchors' scale, by weighted least squares in score space (ARCHITECTURE §9.4)."""
    used = [a for a in anchors if a.result.pairs > 0]
    if not used:
        raise ValueError("need at least one anchor with games")

    def weight(a: AnchorResult) -> float:
        # A pair sample without spread would give infinite weight; floor the variance at that of
        # a single draw-or-win pair (1/64) so a tiny one-sided sample cannot dominate the fit.
        return a.result.pairs / max(a.result.variance, 1.0 / 64.0)

    def residual(r: float) -> float:
        return sum(
            weight(a) * _score_derivative(r - a.rating) * (a.result.mean - score_from_elo(r - a.rating)) for a in used
        )

    lo = min(a.rating for a in used) - 800.0
    hi = max(a.rating for a in used) + 800.0
    # residual is positive below the solution and negative above it.
    if residual(lo) <= 0.0:
        rating = lo
    elif residual(hi) >= 0.0:
        rating = hi
    else:
        for _ in range(200):
            mid = (lo + hi) / 2.0
            if residual(mid) > 0.0:
                lo = mid
            else:
                hi = mid
        rating = (lo + hi) / 2.0

    info = [weight(a) * _score_derivative(rating - a.rating) ** 2 for a in used]
    total_info = sum(info)
    sigma_stat = 1.0 / math.sqrt(total_info)
    sigma_anchor = math.sqrt(sum((i / total_info * a.uncertainty) ** 2 for i, a in zip(info, used, strict=True)))
    sigma_total = math.hypot(sigma_stat, sigma_anchor)
    flagged = tuple(a.name for a in used if not 0.1 <= a.result.mean <= 0.9)
    return RatingFit(
        rating=rating,
        sigma_stat=sigma_stat,
        sigma_anchor=sigma_anchor,
        sigma_total=sigma_total,
        lower=rating - Z95 * sigma_total,
        upper=rating + Z95 * sigma_total,
        flagged=flagged,
    )
