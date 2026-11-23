"""Human-like stylized bots: complexity-aware Boltzmann sampling over MultiPV candidates.

Implements ARCHITECTURE.md §5.2-5.5. The formulas for the temperature and the
blunder cap are shared with ``core/include/personality.hpp``; keep them identical.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Iterable, Sequence
from importlib import resources
from importlib.resources.abc import Traversable

from .engine_client import EngineClient
from .schemas import Analysis, BookResult, BotDecision, BotProfile, CandidateProbability, TimeModel

TEMPERATURE_COMPLEXITY_ALPHA = 1.0
DETERMINISTIC_TEMPERATURE = 0.5  # at or below this the best move is played deterministically
OPENING_TIME_FACTOR = 0.5


def _check_complexity(complexity: float) -> None:
    if not 0.0 <= complexity <= 1.0:  # also rejects NaN
        raise ValueError(f"complexity must be in [0, 1], got {complexity}")


def elo_temperature_factor(target_elo: int) -> float:
    """``2 ** ((2600 - Elo) / 400)``: the temperature doubles for every 400 Elo below 2600."""
    return float(2.0 ** ((2600.0 - target_elo) / 400.0))


def effective_temperature(base_temperature: float, target_elo: int, complexity: float) -> float:
    """``T = T0 * factor(Elo) * (1 + alpha * C)`` in centipawns."""
    _check_complexity(complexity)
    if base_temperature < 0:
        raise ValueError(f"base temperature must be >= 0, got {base_temperature}")
    return base_temperature * elo_temperature_factor(target_elo) * (1.0 + TEMPERATURE_COMPLEXITY_ALPHA * complexity)


def blunder_cap(target_elo: int, complexity: float) -> float:
    """Largest loss vs the best candidate a player of this strength may choose (centipawns)."""
    _check_complexity(complexity)
    return (100.0 + 0.35 * max(0.0, 2800.0 - target_elo)) * (0.5 + complexity)


# --------------------------------------------------------------------------- portable sampler (§5.5)
_MASK64 = (1 << 64) - 1


class SplitMix64:
    """The bot's random stream, bit-identical to the engine's ``BotRng`` (``core/include/bot_sampler.hpp``)."""

    def __init__(self, seed: int) -> None:
        self._state = seed & _MASK64

    def next(self) -> int:
        self._state = (self._state + 0x9E3779B97F4A7C15) & _MASK64
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
        return z ^ (z >> 31)

    def uniform(self) -> float:
        """``(x >> 11) * 2**-53``: a double in [0, 1)."""
        return (self.next() >> 11) * 2.0**-53


def boltzmann_weights(scores: Sequence[int], temperature: float, cap: float) -> list[float]:
    """Unnormalised §5.3 weights in candidate order: ``exp((E_i - E_1) / T)``, 0 beyond the cap; one-hot on the
    first best candidate when ``T <= 0.5``. The same arithmetic as the engine, so the choice matches it."""
    if not scores:
        raise ValueError("at least one candidate is required")
    best = max(scores)
    best_index = scores.index(best)
    if temperature <= DETERMINISTIC_TEMPERATURE:
        return [1.0 if i == best_index else 0.0 for i in range(len(scores))]
    return [0.0 if best - s > cap else math.exp((s - best) / temperature) for s in scores]


def sample_index(weights: Sequence[float], u: float) -> int:
    """Inverse CDF over unnormalised weights (§5.5): the first index with a positive weight whose left-to-right
    cumulative sum exceeds ``u * total``; leftovers fall to the last positive weight."""
    positive = [i for i, w in enumerate(weights) if w > 0]
    if not positive:
        raise ValueError("at least one weight must be positive")
    total = 0.0
    for w in weights:  # plain left-to-right sum, as the engine does (not math.fsum)
        total += w
    target = u * total
    cumulative = 0.0
    for i, w in enumerate(weights):
        cumulative += w
        if w > 0 and target < cumulative:
            return i
    return positive[-1]


def boltzmann_probabilities(scores: Sequence[int], temperature: float, cap: float) -> list[float]:
    """Softmax over normalised candidate scores, with candidates losing more than ``cap`` masked out.

    ``P(i) = exp((E_i - E_1) / T) / sum_j exp((E_j - E_1) / T)`` over the unmasked candidates,
    where ``E_1`` is the best score. With ``T <= 0.5`` the (first) best candidate gets probability 1.
    """
    if not scores:
        raise ValueError("at least one candidate is required")
    if temperature < 0 or math.isnan(temperature):
        raise ValueError(f"temperature must be >= 0, got {temperature}")
    if cap < 0 or math.isnan(cap):
        raise ValueError(f"blunder cap must be >= 0, got {cap}")
    weights = boltzmann_weights(scores, temperature, cap)
    total = math.fsum(weights)
    return [w / total for w in weights]


def think_time(
    model: TimeModel,
    *,
    complexity: float,
    legal_moves: int,
    fullmove: int,
    phase: int,
    rng: random.Random,
    remaining_s: float | None = None,
    increment_s: float = 0.0,
) -> float:
    """Human-like thinking time in seconds (ARCHITECTURE.md §5.4). Draws one log-normal sample from ``rng``."""
    _check_complexity(complexity)
    noise = rng.lognormvariate(0.0, model.variance)
    if legal_moves <= 1:
        return model.min_seconds
    f_phase = OPENING_TIME_FACTOR if fullmove < 10 and phase >= 20 else 1.0
    t = model.base_seconds * (0.6 + model.complexity_factor * complexity) * f_phase * noise
    upper = math.inf if remaining_s is None else remaining_s / 20.0 + 0.8 * increment_s
    return max(model.min_seconds, min(t, upper))


def book_think_time(
    model: TimeModel, *, rng: random.Random, remaining_s: float | None = None, increment_s: float = 0.0
) -> float:
    """Thinking time of a book move (ARCHITECTURE.md §7): §5.4 with complexity 0 and the opening factor."""
    t = model.base_seconds * 0.6 * OPENING_TIME_FACTOR * rng.lognormvariate(0.0, model.variance)
    upper = math.inf if remaining_s is None else remaining_s / 20.0 + 0.8 * increment_s
    return max(model.min_seconds, min(t, upper))


# --------------------------------------------------------------------------- presets
def _profile_dir() -> Traversable:
    return resources.files("regence_sdk").joinpath("personalities")


def available_profiles() -> list[str]:
    """Names of the bundled personality presets, sorted."""
    root = _profile_dir()
    return sorted(p.name.removesuffix(".json") for p in root.iterdir() if p.name.endswith(".json"))


def load_profile(name: str) -> BotProfile:
    """Loads and validates a bundled preset (``regence_sdk/personalities/<name>.json``)."""
    if name not in available_profiles():
        raise ValueError(f"unknown profile {name!r}; available: {', '.join(available_profiles())}")
    text = _profile_dir().joinpath(f"{name}.json").read_text(encoding="utf-8")
    profile = BotProfile.model_validate(json.loads(text))
    if profile.name != name:
        raise ValueError(f"preset file {name}.json declares name {profile.name!r}")
    return profile


# --------------------------------------------------------------------------- selector
def _fullmove(fen: str) -> int:
    fields = fen.split()
    return int(fields[5]) if len(fields) >= 6 and fields[5].isdigit() else 1


class BotSelector:
    """Chooses moves for one personality with a reproducible random stream (ARCHITECTURE.md §5.5)."""

    def __init__(self, profile: BotProfile, seed: int | None = None) -> None:
        """``seed=None``: a non-reproducible seed from the operating system (the engine's ``BotSeed`` 0)."""
        self.profile = profile
        self.seed = seed
        self._move_rng = SplitMix64(random.SystemRandom().getrandbits(64) if seed is None else seed)
        self._rng = random.Random(seed)  # think-time noise only (§5.4)

    def decide(self, analysis: Analysis, *, remaining_s: float | None = None, increment_s: float = 0.0) -> BotDecision:
        """Samples one move from a MultiPV analysis searched with this bot's personality."""
        if not analysis.candidates:
            raise ValueError("the position has no legal moves")
        p = self.profile
        complexity = analysis.complexity.score
        temperature = effective_temperature(p.base_temperature, p.target_elo, complexity)
        cap = blunder_cap(p.target_elo, complexity)
        scores = [c.normalized_cp for c in analysis.candidates]
        probs = boltzmann_probabilities(scores, temperature, cap)
        chosen = sample_index(boltzmann_weights(scores, temperature, cap), self._move_rng.uniform())
        seconds = think_time(
            p.time_model,
            complexity=complexity,
            legal_moves=analysis.complexity.legal_moves,
            fullmove=_fullmove(analysis.fen),
            phase=analysis.root_trace.phase,
            rng=self._rng,
            remaining_s=remaining_s,
            increment_s=increment_s,
        )
        candidate = analysis.candidates[chosen]
        return BotDecision(
            profile=p.name,
            move=candidate.move,
            san=candidate.san,
            probability=probs[chosen],
            temperature=temperature,
            complexity=complexity,
            blunder_cap=cap,
            think_time_s=seconds,
            candidates=[
                CandidateProbability(move=c.move, san=c.san, normalized_cp=c.normalized_cp, probability=pr)
                for c, pr in zip(analysis.candidates, probs, strict=True)
            ],
            analysis=analysis,
        )

    def decide_book(
        self, book: BookResult, *, remaining_s: float | None = None, increment_s: float = 0.0
    ) -> BotDecision:
        """Draws a book move in proportion to how often players of this band chose it."""
        if not book.moves:
            raise ValueError("the position is not in the book")
        probs = [m.count / book.total for m in book.moves]
        chosen = sample_index([float(m.count) for m in book.moves], self._move_rng.uniform())
        seconds = book_think_time(
            self.profile.time_model, rng=self._rng, remaining_s=remaining_s, increment_s=increment_s
        )
        move = book.moves[chosen]
        return BotDecision(
            profile=self.profile.name,
            move=move.move,
            san=move.san,
            probability=probs[chosen],
            temperature=0.0,
            complexity=0.0,
            blunder_cap=0.0,
            think_time_s=seconds,
            candidates=[
                CandidateProbability(move=m.move, san=m.san, normalized_cp=0, probability=pr)
                for m, pr in zip(book.moves, probs, strict=True)
            ],
            analysis=None,
            source="book",
        )

    async def choose_move(
        self,
        client: EngineClient,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        remaining_s: float | None = None,
        increment_s: float = 0.0,
    ) -> BotDecision:
        """Plays a human book move when the profile uses the book and the position is in it; otherwise applies
        the personality, runs the MultiPV search and samples a move.

        The engine keeps this personality afterwards (call ``client.reset_profile()`` to undo).
        """
        p = self.profile
        moves = list(moves) if moves is not None else None
        if p.book:
            book = await client.book(fen, moves, elo=p.target_elo)
            if book.moves:
                return self.decide_book(book, remaining_s=remaining_s, increment_s=increment_s)
        await client.apply_profile(p)
        depth = None if p.movetime_ms is not None else p.depth
        analysis = await client.analyse(fen, moves, depth=depth, movetime=p.movetime_ms, multipv=p.multipv)
        return self.decide(analysis, remaining_s=remaining_s, increment_s=increment_s)
