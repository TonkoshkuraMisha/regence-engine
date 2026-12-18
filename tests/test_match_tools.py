"""Milestone 7: statistics, PGN pairing and the bench guard of the match tools (ARCHITECTURE §9).

These tests need neither fastchess nor the engine: they pin the maths and parsing that turn
games into verdicts, so a wrong formula cannot silently accept or reject a change.
"""

from __future__ import annotations

import math
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from tools.build import expected_bench
from tools.match import engine_options, fastchess_llr, fastchess_verdict
from tools.pgn import Game, PairingError, pair_points, parse_pgn
from tools.sprt import (
    AnchorResult,
    Pentanomial,
    Verdict,
    elo_from_score,
    elo_interval,
    fit_rating,
    llr,
    score_from_elo,
    sprt_bounds,
    verdict,
)

# --- Elo <-> score -----------------------------------------------------------------------------


def test_score_of_zero_elo_is_half() -> None:
    assert score_from_elo(0.0) == 0.5


@pytest.mark.parametrize(("score", "elo"), [(0.75, 190.848501887865), (0.25, -190.848501887865), (0.9, 381.70)])
def test_elo_from_score_known_values(score: float, elo: float) -> None:
    assert elo_from_score(score) == pytest.approx(elo, abs=0.01)


@pytest.mark.parametrize("elo", [-800.0, -35.5, 0.0, 5.0, 400.0])
def test_elo_score_round_trip(elo: float) -> None:
    assert elo_from_score(score_from_elo(elo)) == pytest.approx(elo, abs=1e-9)


def test_score_of_400_elo_is_ten_to_one() -> None:
    assert score_from_elo(400.0) == pytest.approx(10 / 11)


@pytest.mark.parametrize("score", [0.0, 1.0, -0.1, 1.5])
def test_elo_from_score_rejects_degenerate_scores(score: float) -> None:
    with pytest.raises(ValueError, match="score"):
        elo_from_score(score)


# --- Pentanomial model ---------------------------------------------------------------------------


def test_pentanomial_from_pair_points() -> None:
    p = Pentanomial.from_pair_points([2.0, 0.0, 1.0, 1.5, 1.0])
    assert p.counts == (1, 0, 2, 1, 1)
    assert p.pairs == 5


def test_pentanomial_mean_and_population_variance() -> None:
    # Pair scores halved: 1, 0, 0.5, 0.75 -> mean 0.5625, E[x^2] = 0.453125.
    p = Pentanomial.from_pair_points([2.0, 0.0, 1.0, 1.5])
    assert p.mean == pytest.approx(0.5625)
    assert p.variance == pytest.approx(0.453125 - 0.5625**2)


def test_pentanomial_rejects_points_outside_the_grid() -> None:
    with pytest.raises(ValueError, match="pair points"):
        Pentanomial.from_pair_points([0.25])
    with pytest.raises(ValueError, match="pair points"):
        Pentanomial.from_pair_points([2.5])


def test_pentanomial_rejects_negative_counts() -> None:
    with pytest.raises(ValueError, match="count"):
        Pentanomial((1, -1, 0, 0, 0))


def test_pentanomial_needs_five_counts() -> None:
    with pytest.raises(ValueError, match="five"):
        Pentanomial((1, 2, 3))


def test_pentanomial_wdl_counts_games() -> None:
    # Every pair is two games, whatever its points.
    p = Pentanomial((1, 1, 1, 1, 1))
    assert p.games == 10


def test_pentanomial_addition() -> None:
    a = Pentanomial((1, 2, 3, 4, 5))
    b = Pentanomial((5, 4, 3, 2, 1))
    assert (a + b).counts == (6, 6, 6, 6, 6)


# --- Elo interval --------------------------------------------------------------------------------


def test_elo_interval_of_an_even_match_is_symmetric() -> None:
    p = Pentanomial((10, 20, 40, 20, 10))
    est = elo_interval(p)
    assert est.elo == pytest.approx(0.0)
    assert est.lower == pytest.approx(-est.upper)
    assert est.lower < 0 < est.upper


def test_elo_interval_matches_the_formula() -> None:
    p = Pentanomial((5, 15, 40, 25, 15))
    n, m, v = p.pairs, p.mean, p.variance
    half = 1.959963984540054 * math.sqrt(v / n)
    est = elo_interval(p)
    assert est.elo == pytest.approx(elo_from_score(m))
    assert est.lower == pytest.approx(elo_from_score(m - half))
    assert est.upper == pytest.approx(elo_from_score(m + half))


def test_elo_interval_narrows_with_more_games() -> None:
    small = elo_interval(Pentanomial((5, 15, 40, 25, 15)))
    large = elo_interval(Pentanomial((50, 150, 400, 250, 150)))
    assert large.elo == pytest.approx(small.elo)
    assert (large.upper - large.lower) < (small.upper - small.lower) / 3


def test_elo_interval_of_a_whitewash_is_infinite() -> None:
    est = elo_interval(Pentanomial((0, 0, 0, 0, 7)))
    assert est.elo == math.inf
    assert est.upper == math.inf


def test_elo_interval_needs_games() -> None:
    with pytest.raises(ValueError, match="no game pairs"):
        elo_interval(Pentanomial((0, 0, 0, 0, 0)))


# --- SPRT ----------------------------------------------------------------------------------------


def test_sprt_bounds_for_five_percent_errors() -> None:
    lower, upper = sprt_bounds(0.05, 0.05)
    assert lower == pytest.approx(-2.944438979)
    assert upper == pytest.approx(2.944438979)


def test_sprt_bounds_asymmetric() -> None:
    lower, upper = sprt_bounds(0.05, 0.1)
    assert lower == pytest.approx(math.log(0.1 / 0.95))
    assert upper == pytest.approx(math.log(0.9 / 0.05))


def test_llr_matches_the_normal_approximation() -> None:
    p = Pentanomial((30, 120, 300, 140, 40))
    s0, s1 = score_from_elo(0.0), score_from_elo(5.0)
    expected = p.pairs * (s1 - s0) * (2 * p.mean - s0 - s1) / (2 * p.variance)
    assert llr(p, 0.0, 5.0) == pytest.approx(expected)


def test_llr_is_zero_halfway_between_the_hypotheses() -> None:
    # Pair points symmetric around 1 give mean 0.5, halfway between elo0 = -5 and elo1 = +5.
    assert llr(Pentanomial((10, 20, 40, 20, 10)), -5.0, 5.0) == pytest.approx(0.0)


def test_llr_sign_follows_the_evidence() -> None:
    winning = Pentanomial((10, 30, 100, 50, 20))
    losing = Pentanomial((20, 50, 100, 30, 10))
    assert llr(winning, 0.0, 5.0) > 0
    assert llr(losing, 0.0, 5.0) < 0


def test_llr_grows_linearly_with_the_sample() -> None:
    p = Pentanomial((10, 30, 100, 50, 20))
    q = Pentanomial((20, 60, 200, 100, 40))
    assert llr(q, 0.0, 5.0) == pytest.approx(2 * llr(p, 0.0, 5.0))


def test_llr_without_spread_is_zero() -> None:
    assert llr(Pentanomial((0, 0, 9, 0, 0)), 0.0, 5.0) == 0.0
    assert llr(Pentanomial((0, 0, 0, 0, 0)), 0.0, 5.0) == 0.0


def test_llr_rejects_inverted_hypotheses() -> None:
    with pytest.raises(ValueError, match="elo0"):
        llr(Pentanomial((1, 1, 1, 1, 1)), 5.0, 0.0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (3.0, Verdict.H1),
        (2.944438980, Verdict.H1),
        (-3.0, Verdict.H0),
        (0.0, Verdict.CONTINUE),
        (2.9, Verdict.CONTINUE),
    ],
)
def test_verdict(value: float, expected: Verdict) -> None:
    assert verdict(value, sprt_bounds(0.05, 0.05)) is expected


# --- Gauntlet fit --------------------------------------------------------------------------------


def test_single_anchor_fit_is_the_anchor_plus_the_match_elo() -> None:
    p = Pentanomial((5, 15, 40, 25, 15))
    fit = fit_rating([AnchorResult("a", 2000.0, 20.0, p)])
    assert fit.rating == pytest.approx(2000.0 + elo_from_score(p.mean), abs=1e-6)
    # With one anchor its uncertainty passes through unchanged.
    assert fit.sigma_anchor == pytest.approx(20.0)


def test_symmetric_anchors_fit_the_midpoint() -> None:
    p = Pentanomial((5, 15, 40, 25, 15))
    mirrored = Pentanomial(tuple(reversed(p.counts)))
    fit = fit_rating([AnchorResult("low", 2000.0, 20.0, p), AnchorResult("high", 2400.0, 20.0, mirrored)])
    assert fit.rating == pytest.approx(2200.0, abs=1e-6)


def test_fit_recovers_a_known_rating() -> None:
    # Pair-score distributions whose means are exactly the expected scores of a 2250 player.
    true = 2250.0
    anchors = []
    for name, r in [("a", 1950.0), ("b", 2150.0), ("c", 2400.0)]:
        s = score_from_elo(true - r)
        anchors.append(AnchorResult(name, r, 15.0, _penta_with_mean(s)))
    fit = fit_rating(anchors)
    assert fit.rating == pytest.approx(true, abs=0.5)
    assert fit.lower < true < fit.upper


def test_fit_total_sigma_combines_stat_and_anchor() -> None:
    p = Pentanomial((5, 15, 40, 25, 15))
    fit = fit_rating([AnchorResult("a", 2000.0, 20.0, p), AnchorResult("b", 2100.0, 30.0, p)])
    assert fit.sigma_total == pytest.approx(math.hypot(fit.sigma_stat, fit.sigma_anchor))
    assert fit.upper - fit.rating == pytest.approx(1.959963984540054 * fit.sigma_total)


def test_fit_flags_uninformative_anchors() -> None:
    crushed = Pentanomial((0, 0, 1, 4, 45))  # mean > 0.9
    fair = Pentanomial((5, 15, 40, 25, 15))
    fit = fit_rating([AnchorResult("weak", 1500.0, 20.0, crushed), AnchorResult("peer", 2000.0, 20.0, fair)])
    assert fit.flagged == ("weak",)


def test_fit_trusts_the_less_noisy_anchor_more() -> None:
    # Mirror-symmetric anchors: one implies 2150, the other 2250. With equal precision the fit is 2200;
    # the first sample is all-or-nothing pairs (high variance), so the fit must lean towards 2250.
    s = score_from_elo(150.0)
    n = 100_000
    k = round(s * n)
    noisy = Pentanomial((n - k, 0, 0, 0, k))  # pairs scoring 0 or 2, mean s
    precise = _penta_with_mean(1.0 - s)
    fit = fit_rating([AnchorResult("noisy", 2000.0, 0.0, noisy), AnchorResult("precise", 2400.0, 0.0, precise)])
    assert fit.rating > 2230.0


def test_fit_needs_an_anchor_with_games() -> None:
    with pytest.raises(ValueError, match="anchor"):
        fit_rating([])
    with pytest.raises(ValueError, match="anchor"):
        fit_rating([AnchorResult("a", 2000.0, 20.0, Pentanomial((0, 0, 0, 0, 0)))])


def _penta_with_mean(s: float) -> Pentanomial:
    """Large sample on the two grid points around s, with mean s to within 1e-5."""
    n = 100_000
    lo = min(3, int(s * 4))  # grid index just below s
    k = round((s - lo / 4) * 4 * n)
    counts = [0] * 5
    counts[lo], counts[lo + 1] = n - k, k
    return Pentanomial(tuple(counts))


# --- PGN pairing ---------------------------------------------------------------------------------

FEN_A = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
FEN_B = "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def _game(white: str, black: str, result: str, fen: str, rnd: str) -> str:
    return (
        f'[Event "test"]\n[Round "{rnd}"]\n[White "{white}"]\n[Black "{black}"]\n'
        f'[Result "{result}"]\n[SetUp "1"]\n[FEN "{fen}"]\n\n1. Nf3 {{+0.20/10 0.1s}} Nc6 {result}\n\n'
    )


def test_parse_pgn_reads_tags() -> None:
    games = parse_pgn(_game("dev", "base", "1-0", FEN_A, "1") + _game("base", "dev", "1/2-1/2", FEN_A, "2"))
    assert games == [
        Game(white="dev", black="base", result="1-0", fen=FEN_A, round=1),
        Game(white="base", black="dev", result="1/2-1/2", fen=FEN_A, round=2),
    ]


def test_parse_pgn_ignores_braces_and_brackets_in_movetext() -> None:
    text = _game("dev", "base", "0-1", FEN_A, "3").replace("Nc6", 'Nc6 {[White "x"] tricky}')
    assert parse_pgn(text) == [Game("dev", "base", "0-1", FEN_A, 3)]


def test_pair_points_from_the_engine_point_of_view() -> None:
    text = (
        _game("dev", "base", "1-0", FEN_A, "1")  # dev wins with white
        + _game("base", "dev", "1-0", FEN_A, "2")  # dev loses with black -> pair 1.0
        + _game("dev", "base", "1/2-1/2", FEN_B, "3")
        + _game("base", "dev", "0-1", FEN_B, "4")  # draw + win -> pair 1.5
    )
    pairs = pair_points(parse_pgn(text), "dev")
    assert sorted(pairs.points) == [1.0, 1.5]
    assert pairs.unpaired == 0


def test_pairing_does_not_depend_on_file_order() -> None:
    # With concurrency, games of different pairs interleave in the PGN.
    text = (
        _game("dev", "base", "1-0", FEN_A, "1")
        + _game("dev", "base", "0-1", FEN_B, "3")
        + _game("base", "dev", "0-1", FEN_A, "2")
        + _game("base", "dev", "1/2-1/2", FEN_B, "4")
    )
    pairs = pair_points(parse_pgn(text), "dev")
    assert sorted(pairs.points) == [0.5, 2.0]


def test_repeated_openings_pair_in_round_order() -> None:
    text = (
        _game("dev", "base", "1-0", FEN_A, "1")
        + _game("base", "dev", "1-0", FEN_A, "2")
        + _game("dev", "base", "0-1", FEN_A, "5")
        + _game("base", "dev", "1-0", FEN_A, "6")
    )
    pairs = pair_points(parse_pgn(text), "dev")
    assert sorted(pairs.points) == [0.0, 1.0]


def test_repeated_openings_pair_by_round_even_when_the_file_is_out_of_order() -> None:
    text = (
        _game("dev", "base", "1-0", FEN_A, "5")
        + _game("dev", "base", "0-1", FEN_A, "1")
        + _game("base", "dev", "1-0", FEN_A, "6")
        + _game("base", "dev", "0-1", FEN_A, "2")
    )
    pairs = pair_points(parse_pgn(text), "dev")
    assert sorted(pairs.points) == [1.0, 1.0]


def test_incomplete_pair_is_counted_and_left_out() -> None:
    text = _game("dev", "base", "1-0", FEN_A, "1") + _game("base", "dev", "1-0", FEN_A, "2")
    text += _game("dev", "base", "1-0", FEN_B, "3")
    pairs = pair_points(parse_pgn(text), "dev")
    assert pairs.points == [1.0]
    assert pairs.unpaired == 1


def test_pair_with_the_same_colours_is_an_error() -> None:
    text = _game("dev", "base", "1-0", FEN_A, "1") + _game("dev", "base", "1-0", FEN_A, "2")
    with pytest.raises(PairingError, match="colours"):
        pair_points(parse_pgn(text), "dev")


def test_unfinished_game_is_an_error() -> None:
    text = _game("dev", "base", "*", FEN_A, "1") + _game("base", "dev", "1-0", FEN_A, "2")
    with pytest.raises(PairingError, match="unfinished"):
        pair_points(parse_pgn(text), "dev")


def test_game_without_the_engine_is_an_error() -> None:
    text = _game("x", "y", "1-0", FEN_A, "1") + _game("y", "x", "1-0", FEN_A, "2")
    with pytest.raises(PairingError, match="dev"):
        pair_points(parse_pgn(text), "dev")


def _startpos_game(white: str, black: str, result: str, rnd: str) -> str:
    return f'[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n[Round "{rnd}"]\n\n1. e4 {result}\n\n'


def test_games_without_fen_pair_as_start_position_repeats_by_round() -> None:
    # A `startpos` gauntlet: fastchess writes no [FEN] tag, both games of a pair share the round,
    # and the file is in finishing order, not round order.
    text = (
        _startpos_game("base", "dev", "0-1", "2")
        + _startpos_game("dev", "base", "1-0", "1")
        + _startpos_game("base", "dev", "1/2-1/2", "1")
        + _startpos_game("dev", "base", "0-1", "2")
        + _startpos_game("dev", "base", "1-0", "3")
    )
    pairs = pair_points(parse_pgn(text), "dev")
    assert sorted(pairs.points) == [1.0, 1.5]
    assert pairs.unpaired == 1


def test_games_without_fen_still_need_reversed_colours() -> None:
    text = _startpos_game("dev", "base", "1-0", "1") + _startpos_game("dev", "base", "1-0", "1")
    with pytest.raises(PairingError, match="colours"):
        pair_points(parse_pgn(text), "dev")


def test_pair_points_feed_the_pentanomial() -> None:
    text = (
        _game("dev", "base", "1-0", FEN_A, "1")
        + _game("base", "dev", "0-1", FEN_A, "2")
        + _game("dev", "base", "0-1", FEN_B, "3")
        + _game("base", "dev", "1/2-1/2", FEN_B, "4")
    )
    p = Pentanomial.from_pair_points(pair_points(parse_pgn(text), "dev").points)
    assert p.counts == (0, 1, 0, 0, 1)


# --- Bench guard ---------------------------------------------------------------------------------


def test_expected_bench_reads_the_last_bench_line() -> None:
    message = "Search: add IIR\n\nBench: 123\n\nFixup.\n\nBench: 1221316\n\nCo-Authored-By: someone\n"
    assert expected_bench(message) == 1221316


@pytest.mark.parametrize("line", ["Bench: 1,221,316", "bench: 1221316", "Bench:1221316", "  Bench: 1221316  "])
def test_expected_bench_formats(line: str) -> None:
    assert expected_bench(f"Subject\n\n{line}\n") == 1221316


@pytest.mark.parametrize("message", ["Subject only", "Subject\n\nBench: soon\n", "Mentions Bench: 5 mid-line\n"])
def test_expected_bench_missing(message: str) -> None:
    assert expected_bench(message) is None


# --- fastchess output ----------------------------------------------------------------------------

FASTCHESS_TAIL = """--------------------------------------------------
Results of dev vs base (2+0.02, NULL, 16MB, UHO_Lichess_4852_v1.epd):
Elo: -65.92 +/- 110.93, nElo: -107.51 +/- 170.24
LOS: 10.79 %, DrawRatio: 50.00 %, PairsRatio: 0.33
Games: 16, Wins: 4, Losses: 7, Draws: 5, Points: 6.5 (40.62 %)
Ptnml(0-2): [1, 2, 4, 1, 0], WL/DD Ratio: 3.00
LLR: -0.12 (-3.9%) (-2.94, 2.94) [0.00, 5.00]
--------------------------------------------------
"""


def test_fastchess_llr_reads_the_last_report() -> None:
    # Copied from a real fastchess v1.8.3-alpha run (ARCHITECTURE §9.3).
    log = FASTCHESS_TAIL.replace("LLR: -0.12", "LLR: 1.50") + FASTCHESS_TAIL
    assert fastchess_llr(log) == -0.12
    assert fastchess_llr("Started game 1 of 16 (dev vs base)") is None


def test_fastchess_rounded_llr_at_the_bound_counts_as_reached() -> None:
    bounds = sprt_bounds(0.05, 0.05)
    assert fastchess_verdict(2.94, bounds) is Verdict.H1  # printed from 2.9449 or more
    assert fastchess_verdict(-2.94, bounds) is Verdict.H0
    assert fastchess_verdict(2.93, bounds) is Verdict.CONTINUE


def test_own_statistics_match_a_real_fastchess_report() -> None:
    p = Pentanomial((1, 2, 4, 1, 0))
    assert p.games == 16
    assert elo_interval(p).elo == pytest.approx(-65.92, abs=0.005)
    assert llr(p, 0.0, 5.0) == pytest.approx(-0.12, abs=0.005)


# --- Process lifetime ----------------------------------------------------------------------------

_HELPER = """
import subprocess, sys, time
sys.path.insert(0, {root!r})
from tools.proc import spawn_tied
sleeper = [sys.executable, "-c", "import time; time.sleep(120)"]
child = spawn_tied(sleeper) if {tied} else subprocess.Popen(sleeper)
print(child.pid, flush=True)
time.sleep(120)
"""


def _orphan_survives(tied: bool, wait_s: float) -> bool:
    """Starts a helper that spawns a sleeper, kills the helper hard, reports whether the sleeper lives on."""
    root = str(Path(__file__).resolve().parents[1])
    helper = subprocess.Popen(
        [sys.executable, "-c", _HELPER.format(root=root, tied=tied)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert helper.stdout is not None  # stdout=PIPE was requested
        child = psutil.Process(int(helper.stdout.readline()))
    finally:
        helper.kill()
        helper.wait(timeout=10)
    # A killed orphan whose new parent never reaps it (PID 1 of a container is often `tail -f /dev/null`)
    # stays a zombie: terminated, but its PID still exists. It counts as dead.
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            if child.status() == psutil.STATUS_ZOMBIE:
                return False
        except psutil.NoSuchProcess:
            return False
        time.sleep(0.05)
    child.kill()
    return True


def test_spawned_children_die_with_the_runner() -> None:
    assert not _orphan_survives(tied=True, wait_s=10.0)


def test_plain_children_would_be_orphaned() -> None:
    # Control for the test above: without the tie, a hard-killed runner leaves its child running.
    assert _orphan_survives(tied=False, wait_s=2.0)


# --------------------------------------------------------------------------- engine options of a match side


def test_engine_options_become_fastchess_option_arguments() -> None:
    assert engine_options([r"SyzygyPath=E:\syzygy", "Move Overhead=30"]) == [
        r"option.SyzygyPath=E:\syzygy",
        "option.Move Overhead=30",
    ]
    assert engine_options([]) == []


@pytest.mark.parametrize("bad", ["SyzygyPath", r"=E:\syzygy", " =1"])
def test_engine_options_need_name_and_value(bad: str) -> None:
    with pytest.raises(ValueError, match="NAME=VALUE"):
        engine_options([bad])
