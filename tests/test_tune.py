"""M10: Texel tuner (ARCHITECTURE §10.3, `tools/tune.py`).

The maths is checked on synthetic problems with a known answer; the engine path on the small fixture dataset.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from regence_sdk import EngineClient
from tools.dataset import build_dataset
from tools.tune import (
    Coeffs,
    collect_coeffs,
    evaluate,
    fit,
    fit_k,
    gradient,
    load_coeffs,
    loss,
    parse_defaults,
    render_defaults,
    save_coeffs,
    sigmoid,
)

DATA = Path(__file__).parent / "data"


def _synthetic(n: int, n_params: int, seed: int) -> tuple[Coeffs, np.ndarray, np.ndarray]:
    """Random sparse positions whose results are the expected scores of known parameters."""
    rng = np.random.default_rng(seed)
    per_row = rng.integers(3, 9, size=n)
    indptr = np.concatenate([[0], np.cumsum(per_row)]).astype(np.int64)
    index = np.concatenate([np.sort(rng.choice(n_params, size=k, replace=False)) for k in per_row]).astype(np.int32)
    count = rng.choice([-2, -1, 1, 2], size=indptr[-1]).astype(np.int32)
    true_mg = rng.normal(0, 60, n_params)
    true_eg = rng.normal(0, 60, n_params)
    c = Coeffs(
        indptr=indptr,
        index=index,
        count=count,
        phase=rng.integers(0, 25, size=n).astype(np.int32),
        fixed_mg=rng.integers(-30, 30, size=n).astype(np.int32),
        fixed_eg=rng.integers(-30, 30, size=n).astype(np.int32),
        total=np.zeros(n, dtype=np.int32),
        result=np.zeros(n),
        holdout=np.arange(n) % 10 == 0,
        n_params=n_params,
    )
    e = evaluate(c, true_mg, true_eg)
    c = c.with_result(sigmoid(e, 1.0))
    return c, true_mg, true_eg


def test_sigmoid_is_the_expected_score() -> None:
    assert sigmoid(np.array([0.0]), 1.0)[0] == pytest.approx(0.5)
    assert sigmoid(np.array([400.0]), 1.0)[0] == pytest.approx(1 / 1.1)
    assert sigmoid(np.array([-400.0]), 2.0)[0] == pytest.approx(1 / 101)


def test_evaluate_is_the_tapered_linear_model() -> None:
    c, _, _ = _synthetic(50, 20, 1)
    mg, eg = np.arange(20.0), -np.arange(20.0)
    e = evaluate(c, mg, eg)
    for i in range(50):
        sl = slice(c.indptr[i], c.indptr[i + 1])
        m = float(np.sum(c.count[sl] * mg[c.index[sl]])) + c.fixed_mg[i]
        g = float(np.sum(c.count[sl] * eg[c.index[sl]])) + c.fixed_eg[i]
        assert e[i] == pytest.approx((m * c.phase[i] + g * (24 - c.phase[i])) / 24)


def test_gradient_matches_finite_differences() -> None:
    c, mg, eg = _synthetic(300, 12, 2)
    mg, eg = mg + 25.0, eg - 25.0
    rows = ~c.holdout
    g_mg, g_eg = gradient(c, mg, eg, 1.3, rows)
    h = 1e-3
    for j in range(12):
        for which, grad in ((0, g_mg), (1, g_eg)):
            up = [mg.copy(), eg.copy()]
            down = [mg.copy(), eg.copy()]
            up[which][j] += h
            down[which][j] -= h
            numeric = (loss(c, up[0], up[1], 1.3, rows) - loss(c, down[0], down[1], 1.3, rows)) / (2 * h)
            assert grad[j] == pytest.approx(numeric, rel=1e-4, abs=1e-9)


def test_fit_k_finds_the_scale_of_the_labels() -> None:
    c, mg, eg = _synthetic(2000, 30, 3)
    assert fit_k(c, mg, eg, ~c.holdout) == pytest.approx(1.0, abs=0.01)
    doubled = c.with_result(sigmoid(evaluate(c, mg, eg), 2.0))
    assert fit_k(doubled, mg, eg, ~doubled.holdout) == pytest.approx(2.0, abs=0.02)


def test_fit_recovers_known_parameters() -> None:
    c, true_mg, true_eg = _synthetic(4000, 25, 4)
    rng = np.random.default_rng(5)
    start_mg = true_mg + rng.normal(0, 40, 25)
    start_eg = true_eg + rng.normal(0, 40, 25)
    result = fit(c, start_mg.round().astype(int), start_eg.round().astype(int), epochs=1500, lr=2.0, k=1.0)
    assert result.k == 1.0
    assert result.train_after < result.train_before / 20
    assert result.holdout_after < result.holdout_before / 20
    assert np.max(np.abs(np.array(result.mg) - true_mg)) < 6
    assert np.max(np.abs(np.array(result.eg) - true_eg)) < 6
    assert all(isinstance(v, int) for v in result.mg + result.eg)


async def test_coeffs_from_the_engine_reproduce_its_evaluation(engine: EngineClient, tmp_path: Path) -> None:
    dataset = tmp_path / "positions.txt"
    await build_dataset(engine, [DATA / "fastchess_games.pgn"], dataset, per_game=15, skip_plies=0, seed=1)
    out = tmp_path / "coeffs.npz"
    c = await collect_coeffs(engine, dataset)
    save_coeffs(c, out)
    c = load_coeffs(out)
    n = len(dataset.read_text(encoding="utf-8").splitlines())
    assert len(c.phase) == n > 20
    assert c.n_params == 429
    params = await engine.eval_params()
    e = evaluate(c, np.array(params.mg, dtype=float), np.array(params.eg, dtype=float))
    assert np.max(np.abs(e - c.total)) < 8
    assert set(np.unique(c.result)) <= {0.0, 0.5, 1.0}
    assert 0 < int(c.holdout.sum()) < n


async def test_fit_cli_writes_integer_parameters(engine: EngineClient, tmp_path: Path) -> None:
    dataset = tmp_path / "positions.txt"
    await build_dataset(engine, [DATA / "fastchess_games.pgn"], dataset, per_game=40, skip_plies=0, seed=2)
    c = await collect_coeffs(engine, dataset)
    params = await engine.eval_params()
    result = fit(c, params.mg, params.eg, epochs=50, lr=1.0)
    assert len(result.mg) == len(result.eg) == 429
    assert result.train_after <= result.train_before
    assert 0.1 <= result.k <= 3.0
    doc = json.loads(result.model_dump_json())
    assert set(doc) >= {"mg", "eg", "k", "train_before", "train_after", "holdout_before", "holdout_after"}


DEFAULTS_FILE = Path(__file__).parents[1] / "core" / "src" / "eval_params_default.inc"


def test_defaults_render_and_parse_round_trip() -> None:
    groups = [("material", 0, 5), ("psqt_pawn", 5, 64), ("tempo", 69, 1)]
    mg = list(range(-35, 35))
    eg = [3 * x for x in mg]
    text = render_defaults(groups, mg, eg)
    assert parse_defaults(text) == (mg, eg)
    assert "// psqt_pawn" in text
    psqt_lines = [ln for ln in text.splitlines() if ln.startswith("    {") and ln.count("{") == 8]
    assert len(psqt_lines) == 8
    with pytest.raises(ValueError, match="defaults"):
        parse_defaults(text.replace("{-35, -105},", "{-35},"))


async def test_engine_uses_the_committed_defaults_file(engine: EngineClient) -> None:
    params = await engine.eval_params()
    text = DEFAULTS_FILE.read_text(encoding="utf-8")
    assert parse_defaults(text) == (params.mg, params.eg)
    groups = [(g.name, g.offset, g.size) for g in params.groups]
    assert render_defaults(groups, params.mg, params.eg) == text


def test_l2_keeps_rare_parameters_near_their_start() -> None:
    c, true_mg, true_eg = _synthetic(4000, 25, 6)
    start_mg = (true_mg + 50).round().astype(int)
    start_eg = (true_eg + 50).round().astype(int)
    free = fit(c, start_mg, start_eg, epochs=600, lr=2.0, k=1.0)
    held = fit(c, start_mg, start_eg, epochs=600, lr=2.0, k=1.0, l2=1e-2)
    assert held.l2 == 1e-2
    moved_free = np.abs(np.array(free.mg) - start_mg).mean()
    moved_held = np.abs(np.array(held.mg) - start_mg).mean()
    assert moved_held < moved_free / 5
    assert held.train_after > free.train_after
    zero = fit(c, start_mg, start_eg, epochs=600, lr=2.0, k=1.0, l2=0.0)
    assert zero.mg == free.mg
