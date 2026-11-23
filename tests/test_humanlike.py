"""M11: human-likeness of the bot model (ARCHITECTURE §5.7, `tools/humanlike.py`)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from regence_sdk import EngineClient
from regence_sdk.bot_selector import blunder_cap, boltzmann_probabilities, effective_temperature
from tools.book import DEFAULT_BANDS
from tools.humanlike import (
    HumanMove,
    bot_distribution,
    bot_probability,
    brier_score,
    main,
    measure,
    read_positions,
    sample_positions,
    write_positions,
)

RUY_LOPEZ = (
    "1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 5. O-O Be7 6. Re1 b5 7. Bb3 d6 8. c3 O-O 9. h3 Nb8 10. d4 Nbd7 "
    "11. Nbd2 Bb7 12. Bc2 Re8 13. Nf1 Bf8 14. Ng3 g6 15. a4 c5 16. d5 c4 17. Bg5 h6 18. Be3 Nc5 19. Qd2 h5 "
    "20. Bg5 Be7 *"
)
QGD = (
    "1. d4 d5 2. c4 e6 3. Nc3 Nf6 4. Bg5 Be7 5. e3 O-O 6. Nf3 h6 7. Bh4 b6 8. cxd5 Nxd5 9. Bxe7 Qxe7 10. Nxd5 exd5 "
    "11. Rc1 Be6 12. Qa4 c5 13. Qa3 Rc8 14. Bb5 a6 15. dxc5 bxc5 16. O-O Ra7 17. Be2 Nd7 18. Nd4 Qf8 19. Nxe6 fxe6 "
    "20. e4 d4 1-0"
)


def _game(white: int, black: int, movetext: str, tc: str = "300+0") -> str:
    return f'[WhiteElo "{white}"]\n[BlackElo "{black}"]\n[TimeControl "{tc}"]\n\n{movetext}\n\n'


PGN = (
    _game(1500, 1300, RUY_LOPEZ)
    + _game(2300, 2250, QGD)
    + _game(1500, 1500, RUY_LOPEZ, tc="60+0")  # bullet: skipped
    + _game(1900, 1100, QGD)
    + _game(1600, 2400, RUY_LOPEZ)
)


# --------------------------------------------------------------------------- probabilities
def test_bot_probability_is_the_sampling_distribution() -> None:
    moves = ["e2e4", "d2d4", "g1f3"]
    scores = [40, 25, -300]
    t = effective_temperature(10.0, 1500, 0.4)
    probs = boltzmann_probabilities(scores, t, blunder_cap(1500, 0.4))
    for move, p in zip(moves, probs, strict=True):
        assert bot_probability(moves, scores, 0.4, move, 1500, 10.0) == pytest.approx(p)
    assert bot_probability(moves, scores, 0.4, "a2a3", 1500, 10.0) == 0.0
    assert math.fsum(bot_probability(moves, scores, 0.4, m, 1500, 10.0) for m in moves) == pytest.approx(1.0)
    # T0 = 0: the engine's best move only.
    assert bot_probability(moves, scores, 0.4, "e2e4", 1500, 0.0) == 1.0
    assert bot_probability(moves, scores, 0.4, "d2d4", 1500, 0.0) == 0.0
    # A weaker bot spreads its choice: less weight on the best move.
    assert bot_probability(moves, scores, 0.4, "e2e4", 800, 10.0) < bot_probability(
        moves, scores, 0.4, "e2e4", 2400, 10.0
    )


def test_brier_score_of_a_distribution() -> None:
    assert brier_score({"e2e4": 1.0}, "e2e4") == 0.0
    assert brier_score({"e2e4": 1.0}, "d2d4") == 2.0
    assert brier_score({"e2e4": 0.5, "d2d4": 0.5}, "e2e4") == pytest.approx(0.25 + 0.25 - 1.0 + 1.0)
    assert brier_score({"e2e4": 0.5, "d2d4": 0.5}, "a2a3") == pytest.approx(1.5)
    moves, scores = ["e2e4", "d2d4"], [10, 0]
    dist = bot_distribution(moves, scores, 0.2, 1500, 10.0)
    assert set(dist) == set(moves)
    assert dist["d2d4"] == pytest.approx(bot_probability(moves, scores, 0.2, "d2d4", 1500, 10.0))


# --------------------------------------------------------------------------- sampling
async def test_sample_positions_draws_plies_of_accepted_games(engine: EngineClient) -> None:
    lines = PGN.splitlines(keepends=True)
    positions, stats = await sample_positions(
        engine, [lines], bands=DEFAULT_BANDS, per_band=100, per_game=3, min_ply=16, max_ply=40, seed=7
    )
    assert (stats.games, stats.used, stats.skipped) == (5, 4, 1)
    assert len(positions) == 4 * 3
    rng_again, _ = await sample_positions(
        engine, [lines], bands=DEFAULT_BANDS, per_band=100, per_game=3, min_ply=16, max_ply=40, seed=7
    )
    assert rng_again == positions
    other, _ = await sample_positions(
        engine, [lines], bands=DEFAULT_BANDS, per_band=100, per_game=3, min_ply=16, max_ply=40, seed=8
    )
    assert other != positions

    games: dict[str, list[str]] = {RUY_LOPEZ: [], QGD: []}
    for text in games:
        sans = [t for t in text.split() if not t[0].isdigit() and t not in {"*", "1-0"}]
        replay = await engine.replay(sans)
        games[text] = [replay.fen, *(p.fen for p in replay.plies)]
    ratings = {(1500, 1300): RUY_LOPEZ, (2300, 2250): QGD, (1900, 1100): QGD, (1600, 2400): RUY_LOPEZ}
    for p in positions:
        assert any(p.fen in fens[16:40] for fens in games.values()), p
        white_to_move = p.fen.split()[1] == "w"
        assert any((p.rating == (w if white_to_move else b)) for (w, b) in ratings)
        legal = (await engine.perft(1, p.fen, divide=True)).moves
        assert legal is not None
        assert p.move in legal


async def test_sample_positions_fills_each_band_up_to_its_limit(engine: EngineClient) -> None:
    positions, _ = await sample_positions(
        engine, [PGN.splitlines(keepends=True)], bands=(1000, 2000), per_band=2, per_game=2, min_ply=16, max_ply=40
    )
    low = [p for p in positions if p.rating < 2000]
    high = [p for p in positions if p.rating >= 2000]
    assert len(low) == 2
    assert len(high) == 2


def test_positions_file_round_trips(tmp_path: Path) -> None:
    positions = [HumanMove(fen="8/8/8/8/8/8/8/K6k w - - 0 1", move="a1a2", rating=1234)]
    path = tmp_path / "p.jsonl"
    write_positions(path, positions)
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0]) == {
        "fen": "8/8/8/8/8/8/8/K6k w - - 0 1",
        "move": "a1a2",
        "rating": 1234,
    }
    assert read_positions(path) == positions


# --------------------------------------------------------------------------- measuring
async def test_measure_reports_matching_per_band(engine: EngineClient) -> None:
    positions, _ = await sample_positions(
        engine, [PGN.splitlines(keepends=True)], bands=DEFAULT_BANDS, per_band=100, per_game=3, min_ply=16, max_ply=40
    )
    report = await measure(engine, positions, bands=DEFAULT_BANDS, elos=(800, 1600, 2400), depth=3, multipv=4)
    assert sum(b.positions for b in report.bands) == len(positions)
    for b in report.bands:
        assert 0.0 <= b.engine <= b.coverage <= 1.0
        for elo, value in b.bot.items():
            assert 0.0 <= value <= b.coverage + 1e-12, (elo, value)
        assert b.best_elo in (800, 1600, 2400)
        assert b.brier[b.best_elo] == min(b.brier.values())
        assert all(0.0 <= v <= 2.0 for v in b.brier.values())

    cold = await measure(engine, positions, bands=DEFAULT_BANDS, elos=(800, 2400), depth=3, multipv=4, temperature=0.0)
    for b in cold.bands:
        assert b.bot == {800: b.engine, 2400: b.engine}
        assert b.brier == pytest.approx({800: 2 - 2 * b.engine, 2400: 2 - 2 * b.engine})
        assert b.best_elo == 800  # ties: the lower rating


async def test_measure_skips_forced_moves(engine: EngineClient) -> None:
    # Rook check on the a-file, the bishop covers b2: Kb1 is the only move.
    forced = HumanMove(fen="r6k/8/8/8/3b4/8/8/K7 w - - 0 1", move="a1b1", rating=1500)
    legal = (await engine.perft(1, forced.fen, divide=True)).moves
    assert legal is not None
    assert len(legal) == 1
    report = await measure(engine, [forced], bands=DEFAULT_BANDS, elos=(1500,), depth=2, multipv=2)
    assert all(b.positions == 0 for b in report.bands)
    assert report.skipped_forced == 1


def test_cli_samples_and_measures(tmp_path: Path, engine_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "games.pgn"
    source.write_text(PGN, encoding="utf-8")
    positions = tmp_path / "positions.jsonl"
    engine_args = ["--engine", str(engine_path)]
    assert main(["sample", str(source), "-o", str(positions), "--per-band", "5", "--max-ply", "40", *engine_args]) == 0
    assert len(read_positions(positions)) > 0
    out = tmp_path / "report.json"
    code = main(["measure", str(positions), "--elos", "1000,2000", "--depth", "2", "-o", str(out), *engine_args])
    assert code == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["depth"] == 2
    assert {"band", "positions", "engine", "coverage", "bot", "brier", "best_elo"} <= set(doc["bands"][0])
    assert "best_elo" in capsys.readouterr().out
