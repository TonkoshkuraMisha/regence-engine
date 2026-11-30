"""Milestone 5: stylized bots — softmax sampling, temperature model, time model, presets, style divergence."""

from __future__ import annotations

import math
import random
from collections import Counter
from itertools import pairwise
from typing import Any

import pytest

from regence_sdk import EngineClient, EngineCommandError
from regence_sdk.bot_selector import (
    BotSelector,
    SplitMix64,
    available_profiles,
    blunder_cap,
    boltzmann_probabilities,
    boltzmann_weights,
    effective_temperature,
    elo_temperature_factor,
    load_profile,
    sample_index,
    think_time,
)
from regence_sdk.schemas import TERM_NAMES, BotProfile, Side, TimeModel

PRESETS = ("capablanca_clarity", "club_1400", "kasparov_dynamic", "petrosian_iron", "tal_attacker")


# --------------------------------------------------------------------------- temperature and cap (§5.3)
@pytest.mark.parametrize(("elo", "factor"), [(2600, 1.0), (2200, 2.0), (1800, 4.0), (3000, 0.5), (1400, 8.0)])
def test_elo_temperature_factor(elo: int, factor: float) -> None:
    assert elo_temperature_factor(elo) == pytest.approx(factor)


def test_temperature_is_monotone_in_elo_and_complexity() -> None:
    elos = range(400, 3201, 100)
    temps = [effective_temperature(10.0, elo, 0.3) for elo in elos]
    assert all(a > b for a, b in pairwise(temps))
    cs = [i / 10 for i in range(11)]
    by_c = [effective_temperature(10.0, 1500, c) for c in cs]
    assert all(a < b for a, b in pairwise(by_c))
    assert effective_temperature(10.0, 2600, 1.0) == pytest.approx(20.0)  # (1 + alpha*C), alpha = 1
    assert effective_temperature(0.0, 800, 1.0) == 0.0


def test_blunder_cap_formula_and_monotonicity() -> None:
    assert blunder_cap(2800, 0.0) == pytest.approx(50.0)
    assert blunder_cap(3200, 0.5) == pytest.approx(100.0)
    assert blunder_cap(1400, 0.5) == pytest.approx(590.0)
    caps = [blunder_cap(elo, 0.4) for elo in range(400, 2801, 200)]
    assert all(a > b for a, b in pairwise(caps))
    assert blunder_cap(1500, 0.8) > blunder_cap(1500, 0.2)


@pytest.mark.parametrize("complexity", [-0.1, 1.1, math.nan])
def test_complexity_outside_unit_interval_is_rejected(complexity: float) -> None:
    with pytest.raises(ValueError, match="complexity"):
        effective_temperature(10.0, 2000, complexity)
    with pytest.raises(ValueError, match="complexity"):
        blunder_cap(2000, complexity)


# --------------------------------------------------------------------------- softmax (§5.3)
@pytest.mark.parametrize(
    ("scores", "temperature", "cap"),
    [
        ([50, 40, 10, -30, -200], 30.0, 1000.0),
        ([0, 0, 0], 5.0, 100.0),
        ([1995, 1990, 300], 50.0, 5000.0),
        ([-100, -120, -400, -1999], 80.0, 400.0),
        ([12], 25.0, 50.0),
    ],
)
def test_probabilities_sum_to_one_and_follow_boltzmann(scores: list[int], temperature: float, cap: float) -> None:
    probs = boltzmann_probabilities(scores, temperature, cap)
    assert len(probs) == len(scores)
    assert sum(probs) == pytest.approx(1.0, abs=1e-12)
    best = max(scores)
    allowed = [i for i, s in enumerate(scores) if best - s <= cap]
    for i in allowed:
        for j in allowed:
            expected = math.exp((scores[i] - scores[j]) / temperature)
            assert probs[i] / probs[j] == pytest.approx(expected, rel=1e-9)


def test_equal_scores_get_equal_probability() -> None:
    assert boltzmann_probabilities([7, 7, 7, 7], 20.0, 100.0) == pytest.approx([0.25] * 4)


@pytest.mark.parametrize("temperature", [0.0, 0.1, 0.5])
def test_low_temperature_is_deterministic_argmax(temperature: float) -> None:
    assert boltzmann_probabilities([10, 40, 39, -5], temperature, 1000.0) == [0.0, 1.0, 0.0, 0.0]


def test_temperature_to_zero_converges_to_argmax() -> None:
    scores = [30, 25, 0]
    previous = 0.0
    for t in (100.0, 30.0, 10.0, 3.0, 1.0, 0.6):
        p_best = boltzmann_probabilities(scores, t, 1000.0)[0]
        assert p_best > previous
        previous = p_best
    assert previous > 0.99


def test_cap_masks_candidates_that_lose_too_much() -> None:
    probs = boltzmann_probabilities([100, 80, -150, -900], 1000.0, 200.0)
    assert probs[2] == 0.0
    assert probs[3] == 0.0
    assert probs[0] > probs[1] > 0.0
    assert probs[0] + probs[1] == pytest.approx(1.0)


def test_best_move_always_survives_the_cap() -> None:
    assert boltzmann_probabilities([-50, -51], 10.0, 0.0) == [1.0, 0.0]


@pytest.mark.parametrize(
    ("scores", "temperature", "cap"), [([], 10.0, 100.0), ([1, 2], -1.0, 100.0), ([1, 2], 10.0, -5.0)]
)
def test_invalid_softmax_input_is_rejected(scores: list[int], temperature: float, cap: float) -> None:
    with pytest.raises(ValueError, match=r"candidate|temperature|cap"):
        boltzmann_probabilities(scores, temperature, cap)


# --------------------------------------------------------------------------- time model (§5.4)
def _fixed_rng() -> random.Random:
    """With ``variance=0`` the log-normal factor is exactly 1, so any seeded RNG gives the formula's value."""
    return random.Random(0)


def test_think_time_formula_without_noise() -> None:
    tm = TimeModel(base_seconds=6.0, complexity_factor=1.6, variance=0.0, min_seconds=0.3)
    rng = _fixed_rng()
    middlegame = think_time(tm, complexity=0.5, legal_moves=30, fullmove=20, phase=18, rng=rng)
    assert middlegame == pytest.approx(6.0 * (0.6 + 1.6 * 0.5))
    opening = think_time(tm, complexity=0.5, legal_moves=30, fullmove=5, phase=24, rng=rng)
    assert opening == pytest.approx(middlegame * 0.5)
    late_opening = think_time(tm, complexity=0.5, legal_moves=30, fullmove=12, phase=24, rng=rng)
    assert late_opening == pytest.approx(middlegame)  # fullmove >= 10: no opening discount


def test_think_time_is_monotone_in_complexity() -> None:
    tm = TimeModel(variance=0.0)
    times = [
        think_time(tm, complexity=c / 10, legal_moves=25, fullmove=30, phase=10, rng=_fixed_rng()) for c in range(11)
    ]
    assert all(a < b for a, b in pairwise(times))


def test_think_time_clamps() -> None:
    tm = TimeModel(base_seconds=60.0, variance=0.0, min_seconds=0.5)
    capped = think_time(
        tm, complexity=1.0, legal_moves=30, fullmove=30, phase=10, rng=_fixed_rng(), remaining_s=100.0, increment_s=2.0
    )
    assert capped == pytest.approx(100.0 / 20 + 0.8 * 2.0)
    floor = think_time(tm, complexity=0.0, legal_moves=30, fullmove=30, phase=10, rng=_fixed_rng(), remaining_s=1.0)
    assert floor == pytest.approx(0.5)  # upper bound below t_min -> t_min
    forced = think_time(tm, complexity=1.0, legal_moves=1, fullmove=30, phase=10, rng=_fixed_rng())
    assert forced == pytest.approx(0.5)


def test_think_time_noise_is_lognormal_and_seeded() -> None:
    tm = TimeModel(base_seconds=5.0, complexity_factor=0.0, variance=0.35, min_seconds=0.01)
    a = [think_time(tm, complexity=0.0, legal_moves=20, fullmove=30, phase=8, rng=r) for r in [random.Random(3)] * 400]
    b = [think_time(tm, complexity=0.0, legal_moves=20, fullmove=30, phase=8, rng=r) for r in [random.Random(3)] * 400]
    assert a == b
    logs = [math.log(t / 3.0) for t in a]  # base * 0.6 = 3.0
    mean = sum(logs) / len(logs)
    sd = math.sqrt(sum((x - mean) ** 2 for x in logs) / (len(logs) - 1))
    assert abs(mean) < 0.05
    assert sd == pytest.approx(0.35, abs=0.04)


# --------------------------------------------------------------------------- presets
def test_available_profiles_lists_the_five_presets() -> None:
    assert available_profiles() == list(PRESETS)


@pytest.mark.parametrize("name", PRESETS)
def test_preset_loads_and_validates(name: str) -> None:
    profile = load_profile(name)
    assert profile.name == name
    assert set(profile.weights) == set(TERM_NAMES)
    assert profile.display_name
    assert profile.description
    assert not any("\u0400" <= ch <= "\u04ff" for ch in profile.display_name + profile.description)  # English


def test_unknown_preset_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown profile"):
        load_profile("fischer_random")


def test_preset_styles_are_distinct() -> None:
    tal, petrosian = load_profile("tal_attacker"), load_profile("petrosian_iron")
    assert tal.aggression > petrosian.aggression
    assert tal.caution < petrosian.caution
    assert tal.weights["material"] < petrosian.weights["material"]
    assert load_profile("club_1400").target_elo == 1400


@pytest.mark.parametrize("name", PRESETS)
async def test_preset_round_trips_through_set_personality(engine: EngineClient, name: str) -> None:
    profile = load_profile(name)
    await engine.apply_profile(profile)
    echo = await engine.set_personality({})
    assert echo.name == profile.name
    assert echo.weights == profile.weights
    assert echo.ks_own == profile.caution
    assert echo.ks_enemy == profile.aggression
    assert echo.contempt == profile.contempt
    assert echo.bot.enabled is False  # sampling is done by the SDK, not the engine
    await engine.reset_profile()
    assert (await engine.set_personality({})).name == "neutral"


# --------------------------------------------------------------------------- BotSelector on real analyses
MIDDLEGAME = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP1B1PPP/R2QKB1R w KQ - 0 8"


async def test_decide_matches_softmax_and_is_seeded(engine: EngineClient) -> None:
    profile = load_profile("club_1400")
    analysis = await engine.analyse(MIDDLEGAME, depth=6, multipv=profile.multipv)
    a = BotSelector(profile, seed=42)
    b = BotSelector(profile, seed=42)
    decisions_a = [a.decide(analysis) for _ in range(30)]
    decisions_b = [b.decide(analysis) for _ in range(30)]
    assert decisions_a == decisions_b

    d = decisions_a[0]
    c = analysis.complexity.score
    assert d.complexity == pytest.approx(c)
    assert d.temperature == pytest.approx(effective_temperature(profile.base_temperature, profile.target_elo, c))
    assert d.blunder_cap == pytest.approx(blunder_cap(profile.target_elo, c))
    expected = boltzmann_probabilities([x.normalized_cp for x in analysis.candidates], d.temperature, d.blunder_cap)
    assert [p.probability for p in d.candidates] == pytest.approx(expected)
    assert sum(p.probability for p in d.candidates) == pytest.approx(1.0)
    chosen = next(p for p in d.candidates if p.move == d.move)
    assert d.probability == pytest.approx(chosen.probability)
    assert d.probability > 0
    assert d.think_time_s >= profile.time_model.min_seconds


async def test_sampling_frequencies_match_probabilities(engine: EngineClient) -> None:
    profile = load_profile("club_1400")
    analysis = await engine.analyse(MIDDLEGAME, depth=6, multipv=profile.multipv)
    selector = BotSelector(profile, seed=2024)
    n = 4000
    counts = Counter(selector.decide(analysis).move for _ in range(n))
    probs = {p.move: p.probability for p in selector.decide(analysis).candidates}
    for move, p in probs.items():
        sigma = math.sqrt(p * (1 - p) / n)
        assert abs(counts[move] / n - p) <= 4 * sigma + 1e-9, (move, counts[move] / n, p)


async def test_strong_cold_bot_always_plays_the_engine_move(engine: EngineClient) -> None:
    profile = BotProfile(
        name="cold", display_name="Cold", description="Always the best move", target_elo=3200, base_temperature=0.0
    )
    analysis = await engine.analyse(MIDDLEGAME, depth=6, multipv=4)
    selector = BotSelector(profile, seed=1)
    assert {selector.decide(analysis).move for _ in range(20)} == {analysis.best.move}


async def test_choose_move_searches_with_the_bot_personality(engine: EngineClient) -> None:
    profile = load_profile("tal_attacker")
    selector = BotSelector(profile, seed=3)
    decision = await selector.choose_move(engine, MIDDLEGAME, remaining_s=300.0, increment_s=2.0)
    divided = await engine.perft(1, MIDDLEGAME, divide=True)
    assert divided.moves is not None
    assert decision.move in divided.moves
    assert decision.profile == "tal_attacker"
    assert decision.source == "search"
    assert decision.analysis is not None
    assert decision.analysis.personality == "tal_attacker"
    assert len(decision.candidates) == min(profile.multipv, len(divided.moves))
    assert decision.think_time_s <= 300.0 / 20 + 0.8 * 2.0
    assert (await engine.set_personality({})).name == "tal_attacker"


# --------------------------------------------------------------------------- Tal vs Petrosian (statistical)
# 34 middlegame positions (both colours to move). No position was chosen for this outcome: the first 22 were
# used while defining the metric, the last 12 were only used afterwards as a held-out check.
STYLE_POSITIONS: list[str] = [
    "r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8",
    "r2q1rk1/ppp2ppp/2np1n2/2b1p1B1/2B1P1b1/2NP1N2/PPP2PPP/R2Q1RK1 w - - 0 8",
    "r1b2rk1/pp1nqppp/2pbpn2/3p4/2PP4/2NBPN2/PPQ2PPP/R1B2RK1 w - - 0 9",
    "2rq1rk1/pp1bppbp/3p1np1/4n3/3NP3/1BN1BP2/PPPQ2PP/2KR3R w - - 0 12",
    "r1bqr1k1/pp1nbppp/2p2n2/3p2B1/3P4/2NBP3/PPQ1NPPP/R3K2R w KQ - 0 10",
    "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP1B1PPP/R2QKB1R w KQ - 0 8",
    "rn1q1rk1/pbp1bppp/1p2pn2/3p4/2PP4/1PNBPN2/P4PPP/R1BQ1RK1 w - - 0 9",
    "r2qkb1r/pp1n1ppp/2p1pn2/3p1b2/2PP4/1QN1PN2/PP3PPP/R1B1KB1R w KQkq - 0 7",
    "r1bq1rk1/ppp1npbp/3p2p1/3Pp3/2P1P3/2N2N2/PP2BPPP/R1BQ1RK1 w - - 0 9",
    "r2q1rk1/1b1nbppp/p2ppn2/1p6/3NP3/1BN1BP2/PPPQ2PP/2KR3R w - - 0 12",
    "rnbq1rk1/ppp1ppbp/3p1np1/8/2PPP3/2N2P2/PP4PP/R1BQKBNR w KQ - 1 6",
    "r1bq1rk1/2p1bppp/p1np1n2/1p2p3/4P3/1BP2N1P/PP1P1PP1/RNBQR1K1 w - - 0 9",
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "r1b2rk1/1pq1bppp/p1nppn2/8/3NPP2/2N1B3/PPPQB1PP/2KR3R w - - 0 11",
    "r1bq1rk1/2ppbppp/p1n2n2/1p2p3/4P3/1B3N2/PPPP1PPP/RNBQR1K1 w - - 2 8",
    "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2PP1N2/PP3PPP/RNBQ1RK1 w - - 0 7",
    "r1bq1rk1/pp1nbppp/2p2n2/3p2B1/3P4/2NBP3/PPQ2PPP/R3K1NR w KQ - 2 9",
    "rnbq1rk1/ppp1b1pp/4pn2/3p1p2/2PP4/5NP1/PP2PPBP/RNBQ1RK1 w - - 0 7",
    "r1bq1rk1/pp3ppp/2nbpn2/3p4/3P4/2PBPN2/PP1N1PPP/R2QK2R b KQ - 0 9",
    "r2qr1k1/ppp2ppp/2n2n2/3p1b2/3P4/2PB1N2/PP3PPP/R1BQR1K1 w - - 0 11",
    "r1bqk2r/pp2bppp/2nppn2/8/3NP3/2N1B3/PPP1BPPP/R2QK2R w KQkq - 2 8",
    "rnbq1rk1/pp2ppbp/3p1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R b KQ - 2 8",
    # Held-out positions.
    "r1bqkb1r/pp1n1ppp/2p1pn2/3p4/2PP4/2N1PN2/PP3PPP/R1BQKB1R w KQkq - 1 6",
    "r1bq1rk1/ppp1bppp/2n1pn2/3p4/2PP4/2N1PN2/PP3PPP/R1BQKB1R w KQ - 3 7",
    "rnbq1rk1/1p2bppp/p2ppn2/8/3NP3/2N1B3/PPP1BPPP/R2Q1RK1 w - - 0 9",
    "r1bq1rk1/pp1pppbp/2n2np1/8/2PNP3/2N1B3/PP2BPPP/R2QK2R w KQ - 3 8",
    "r2q1rk1/pb1nbppp/1p2pn2/2pp4/3P4/1P1BPN2/PB1N1PPP/R2Q1RK1 w - - 0 10",
    "r1bqr1k1/ppp2ppp/2np1n2/2b1p3/2B1P3/2PP1N1P/PP3PP1/RNBQR1K1 w - - 1 8",
    "rn1qkb1r/pp2pppp/2p2n2/5b2/P1pP4/2N2N2/1P2PPPP/R1BQKB1R w KQkq - 1 6",
    "r2qkb1r/pp2pppp/2n2n2/3p1b2/3P1B2/2N1PN2/PP3PPP/R2QKB1R w KQkq - 1 7",
    "r1bq1rk1/pp2nppp/2n1p3/2ppP3/3P4/P1PB4/2P2PPP/R1BQK1NR w KQ - 1 9",
    "r1b1k2r/ppppqppp/2n2n2/2b1p3/2B1P3/2PP1N2/PP3PPP/RNBQK2R w KQkq - 1 6",
    "r2q1rk1/ppp1bppp/2n1bn2/3p4/3P4/2NBPN2/PP3PPP/R1BQ1RK1 w - - 5 9",
    "rnbqr1k1/ppp1bppp/5n2/3p4/3P4/2NB1N2/PPP2PPP/R1BQ1RK1 w - - 4 8",
]


async def _pressure(engine: EngineClient, fen: str, move: str, san: str) -> int:
    """ARCHITECTURE.md §8 aggression metric: pressure on the opponent's king and pieces after `move`."""
    after = await engine.eval_json(fen, [move])
    opponent: Side = "black" if fen.split()[1] == "w" else "white"
    f = after.features[opponent]
    gives_check = san.endswith(("+", "#"))
    return f["king_attack_units"] + 10 * (f["threatened_pieces"] + f["hanging_pieces"]) + 40 * gives_check


@pytest.mark.slow
async def test_tal_is_more_aggressive_than_petrosian(engine: EngineClient) -> None:
    async def per_position(profile_name: str) -> list[float]:
        profile = load_profile(profile_name)
        means = []
        for i, fen in enumerate(STYLE_POSITIONS):
            selector = BotSelector(profile, seed=1000 + i)
            values = []
            for _ in range(2):
                decision = await selector.choose_move(engine, fen)
                await engine.reset_profile()
                values.append(await _pressure(engine, fen, decision.move, decision.san))
            means.append(sum(values) / len(values))
        return means

    assert len(STYLE_POSITIONS) >= 10
    tal = await per_position("tal_attacker")
    petrosian = await per_position("petrosian_iron")
    mean_tal, mean_petrosian = sum(tal) / len(tal), sum(petrosian) / len(petrosian)
    more = sum(t > p for t, p in zip(tal, petrosian, strict=True))
    less = sum(t < p for t, p in zip(tal, petrosian, strict=True))
    assert mean_tal > mean_petrosian, (mean_tal, mean_petrosian)
    assert more > less, (more, less)  # not carried by a single position


# --------------------------------------------------------------------------- portable sampler, engine = SDK (§5.5)
def test_splitmix64_known_answers() -> None:
    rng = SplitMix64(0)
    assert [rng.next() for _ in range(3)] == [0xE220A8397B1DCDAF, 0x6E789E6AA1B965F4, 0x06C45D188009454F]
    u = SplitMix64(0).uniform()
    assert u == (0xE220A8397B1DCDAF >> 11) / 2**53
    assert all(0.0 <= SplitMix64(s).uniform() < 1.0 for s in (1, 2**63, 2**64 - 1))


def test_sample_index_rules() -> None:
    weights = [1.0, 0.0, 3.0]
    assert sample_index(weights, 0.0) == 0
    assert sample_index(weights, 0.2499) == 0
    assert sample_index(weights, 0.25) == 2  # a zero weight is never chosen
    assert sample_index(weights, 0.9999999999999999) == 2
    assert sample_index([0.0, 2.0, 0.0], 0.0) == 1
    with pytest.raises(ValueError, match="positive"):
        sample_index([0.0, 0.0], 0.5)


def test_boltzmann_weights_follow_the_probabilities() -> None:
    scores = [120, 100, 40, -300]
    w = boltzmann_weights(scores, 50.0, 200.0)
    assert w[0] == 1.0
    assert w[3] == 0.0  # masked by the cap
    assert [x / math.fsum(w) for x in w] == pytest.approx(boltzmann_probabilities(scores, 50.0, 200.0))
    assert boltzmann_weights(scores, 0.5, 1000.0) == [1.0, 0.0, 0.0, 0.0]


def test_selector_draws_once_per_decision_from_the_seeded_stream() -> None:
    """The move choice uses the §5.5 stream only, one draw per decision, whatever the number of candidates."""
    probe = SplitMix64(77)
    expected_u = [probe.uniform() for _ in range(3)]
    selector = BotSelector(load_profile("club_1400"), seed=77)
    assert [selector._move_rng.uniform() for _ in range(3)] == expected_u


async def _bot_sample(engine: EngineClient, command: str) -> dict[str, Any]:
    async with engine._lock:
        return await engine._json_command(command, "bot_sample", 10.0)


async def test_engine_and_sdk_samplers_agree(engine: EngineClient) -> None:
    """1,000 random cases: the engine's bot sampler (`bot_sample`) and the SDK give identical weights and moves."""
    rng = random.Random(20261123)
    for case in range(1000):
        n = rng.randint(1, 8)
        scores = sorted((rng.randint(-2000, 2000) for _ in range(n)), reverse=True)
        if case % 10 == 0 and n > 1:
            scores[1] = scores[0]  # ties for the best score
        elo, t0, c = rng.randint(400, 3200), rng.randint(0, 300), rng.randint(0, 1000) / 1000
        seed, draws = rng.getrandbits(64), rng.randint(1, 5)
        reply = await _bot_sample(
            engine,
            f"bot_sample seed {seed} draws {draws} elo {elo} temperature {t0} complexity {c!r} scores "
            + " ".join(map(str, scores)),
        )
        weights = boltzmann_weights(scores, effective_temperature(t0, elo, c), blunder_cap(elo, c))
        assert reply["weights"] == weights, (case, scores, elo, t0, c)
        stream = SplitMix64(seed)
        expected = []
        for _ in range(draws):
            u = stream.uniform()
            expected.append({"u": u, "choice": sample_index(weights, u)})
        assert reply["draws"] == expected, (case, seed)


async def test_engine_and_sdk_book_samplers_agree(engine: EngineClient) -> None:
    rng = random.Random(7)
    for _ in range(200):
        counts = [rng.choice([0, 1, 5, 17, 1000, 123456]) for _ in range(rng.randint(1, 12))]
        counts[rng.randrange(len(counts))] = rng.randint(1, 50)
        seed = rng.getrandbits(64)
        reply = await _bot_sample(engine, f"bot_sample seed {seed} draws 4 weights " + " ".join(map(str, counts)))
        stream = SplitMix64(seed)
        assert [d["choice"] for d in reply["draws"]] == [
            sample_index([float(x) for x in counts], stream.uniform()) for _ in range(4)
        ]


@pytest.mark.parametrize(
    "command",
    [
        "bot_sample",
        "bot_sample seed 1 draws 1",
        "bot_sample seed x draws 1 weights 1",
        "bot_sample seed 1 draws 0 weights 1",
        "bot_sample seed 1 draws 1001 weights 1",
        "bot_sample seed 1 draws 1 weights 0 0",
        "bot_sample seed 1 draws 1 weights -1 2",
        "bot_sample seed 1 draws 1 elo 1500 temperature 50 complexity 2 scores 10",
        "bot_sample seed 1 draws 1 elo 1500 temperature 50 complexity 0.5",
        "bot_sample seed 1 draws 1 weights " + " ".join(["1"] * 257),
    ],
)
async def test_bot_sample_rejects_bad_input(engine: EngineClient, command: str) -> None:
    with pytest.raises(EngineCommandError) as exc:
        await _bot_sample(engine, command)
    assert exc.value.command == "bot_sample"
    await engine.is_ready()


async def test_engine_bot_choice_follows_the_sampler(engine: EngineClient) -> None:
    """A bot `go` reports a choice consistent with one draw of its seeded stream per move."""
    await engine.set_options({"BotMode": True, "TargetElo": 1200, "Temperature": 150, "BotMultiPV": 4})
    runs: list[list[str]] = []
    for _ in range(2):
        await engine.new_game()  # the same searches (cold TT) ...
        await engine.set_option("BotSeed", 99)  # ... and the stream restarted
        results = [await engine.go(MIDDLEGAME, depth=5) for _ in range(6)]
        runs.append([n for r in results for n in r.notes if n.startswith("bot personality")])
    assert len(runs[0]) == 6  # one draw per move, reported
    assert runs[0] == runs[1]
    # Predict every choice of the last run from its candidates and the §5.5 stream of seed 99.
    stream = SplitMix64(99)
    for result, note in zip(results, runs[1], strict=True):
        fields = note.split()
        temperature, complexity = (
            float(fields[fields.index("temperature") + 1]),
            float(fields[fields.index("complexity") + 1]),
        )
        last = {i.multipv: i for i in result.info if i.depth == 5 and i.multipv is not None}
        lines = [last[k] for k in sorted(last)]
        assert all(i.mate is None and i.score_cp is not None for i in lines)
        scores = [max(-1900, min(1900, i.score_cp or 0)) for i in lines]
        weights = boltzmann_weights(scores, temperature, blunder_cap(1200, complexity))
        predicted = lines[sample_index(weights, stream.uniform())].pv[0]
        assert fields[fields.index("chosen") + 1] == predicted == result.move


async def test_engine_bot_draws_also_for_a_single_candidate(engine: EngineClient) -> None:
    """§5.5: one draw per bot move even when only one move is legal, so the stream stays in step with the SDK."""
    only_move = "k7/8/8/8/8/8/1r6/K7 w - - 0 1"  # Kxb2 is the only legal move
    await engine.set_options({"BotMode": True, "TargetElo": 1200, "Temperature": 150, "BotMultiPV": 4})
    await engine.new_game()
    await engine.set_option("BotSeed", 99)
    assert (await engine.go(only_move, depth=3)).move == "a1b2"
    result = await engine.go(MIDDLEGAME, depth=5)
    note = next(n for n in result.notes if n.startswith("bot personality"))
    fields = note.split()
    temperature = float(fields[fields.index("temperature") + 1])
    complexity = float(fields[fields.index("complexity") + 1])
    last = {i.multipv: i for i in result.info if i.depth == 5 and i.multipv is not None}
    lines = [last[k] for k in sorted(last)]
    scores = [max(-1900, min(1900, i.score_cp or 0)) for i in lines]
    stream = SplitMix64(99)
    stream.uniform()  # spent on the single-move position
    weights = boltzmann_weights(scores, temperature, blunder_cap(1200, complexity))
    assert result.move == lines[sample_index(weights, stream.uniform())].pv[0]
