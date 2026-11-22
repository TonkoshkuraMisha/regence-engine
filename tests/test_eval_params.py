"""M10: tunable evaluation parameters and their coefficients (ARCHITECTURE §10.2).

The tuner relies on one fact: the evaluation is linear in the parameters with the coefficients `eval_coeffs`
reports. These tests check it against the evaluator itself, by changing each parameter and comparing.
"""

from __future__ import annotations

import pytest

from regence_sdk import EngineClient, EngineCommandError
from regence_sdk.fen import mirror_fen
from regence_sdk.schemas import EvalCoeffs
from test_eval_trace import FEN_CORPUS

GROUPS = [
    ("material", 5),
    ("psqt_pawn", 64),
    ("psqt_knight", 64),
    ("psqt_bishop", 64),
    ("psqt_rook", 64),
    ("psqt_queen", 64),
    ("psqt_king", 64),
    ("bishop_pair", 1),
    ("doubled", 1),
    ("isolated", 1),
    ("backward", 1),
    ("connected", 8),
    ("passed", 8),
    ("mobility", 4),
    ("king_shield", 1),
    ("king_missing_shield", 1),
    ("king_semiopen_file", 1),
    ("king_open_file", 1),
    ("threat_by_pawn", 1),
    ("threat_minor_on_major", 1),
    ("threat_rook_on_queen", 1),
    ("hanging_piece", 1),
    ("hanging_pawn", 1),
    ("space", 1),
    ("knight_outpost", 1),
    ("bishop_outpost", 1),
    ("rook_open_file", 1),
    ("rook_semiopen_file", 1),
    ("rook_seventh", 1),
    ("tempo", 1),
]
N_PARAMS = sum(size for _, size in GROUPS)
BENCH_DEPTH = 5


def _model(c: EvalCoeffs, mg: list[int], eg: list[int]) -> float:
    m = sum(n * mg[i] for i, n in c.coeffs) + c.fixed.mg
    e = sum(n * eg[i] for i, n in c.coeffs) + c.fixed.eg
    return (m * c.phase + e * (24 - c.phase)) / 24


async def test_groups_and_defaults(engine: EngineClient) -> None:
    p = await engine.eval_params()
    assert [(g.name, g.size) for g in p.groups] == GROUPS
    assert [g.offset for g in p.groups] == [sum(s for _, s in GROUPS[:i]) for i in range(len(GROUPS))]
    assert len(p.mg) == len(p.eg) == N_PARAMS == 429
    offset = {g.name: g.offset for g in p.groups}
    assert (p.mg[offset["material"] + 1], p.eg[offset["material"] + 1]) == (337, 281)  # knight
    assert (p.mg[offset["tempo"]], p.eg[offset["tempo"]]) == (18, 10)
    assert (p.mg[offset["king_open_file"]], p.eg[offset["king_open_file"]]) == (-15, 0)
    assert p.mg[offset["connected"] : offset["connected"] + 8] == [5, 7, 9, 11, 13, 15, 17, 19]
    assert p.eg[offset["passed"] : offset["passed"] + 8] == [0, 10, 18, 30, 50, 80, 120, 0]


@pytest.mark.parametrize("fen", FEN_CORPUS)
async def test_linear_model_reproduces_the_evaluation(engine: EngineClient, fen: str) -> None:
    p = await engine.eval_params()
    c = await engine.eval_coeffs(fen)
    assert c.total == (await engine.eval_json(fen)).total
    assert [i for i, _ in c.coeffs] == sorted({i for i, _ in c.coeffs})
    assert all(n != 0 for _, n in c.coeffs)
    assert abs(_model(c, p.mg, p.eg) - c.total) < 8


@pytest.mark.parametrize("fen", FEN_CORPUS[:25])
async def test_mirroring_negates_the_coefficients(engine: EngineClient, fen: str) -> None:
    a, b = await engine.eval_coeffs(fen), await engine.eval_coeffs(mirror_fen(fen))
    assert b.coeffs == [(i, -n) for i, n in a.coeffs]
    assert (b.fixed.mg, b.fixed.eg) == (-a.fixed.mg, -a.fixed.eg)
    assert b.total == -a.total


async def test_every_group_moves_the_evaluation_by_its_coefficient(engine: EngineClient) -> None:
    """Changing one parameter by +d (mg and eg) changes `total` by count * d, up to one truncation."""
    p = await engine.eval_params()
    delta = 7
    covered: set[str] = set()
    for fen in FEN_CORPUS:
        c = await engine.eval_coeffs(fen)
        for group in p.groups:
            if group.name in covered:
                continue
            hits = [(i, n) for i, n in c.coeffs if group.offset <= i < group.offset + group.size]
            if not hits:
                continue
            index, count = hits[0]
            await engine.set_eval_param(index, p.mg[index] + delta, p.eg[index] + delta)
            changed = (await engine.eval_json(fen)).total
            await engine.reset_eval_params()
            assert abs(changed - c.total - count * delta) <= 1, (group.name, fen)
            covered.add(group.name)
    assert covered == {name for name, _ in GROUPS}


async def test_search_uses_the_active_parameters_and_reset_restores_them(engine: EngineClient) -> None:
    before = (await engine.bench(BENCH_DEPTH)).nodes
    p = await engine.eval_params()
    pawn = p.groups[0].offset
    changed = await engine.set_eval_param(pawn, 200, 250)
    assert (changed.mg[pawn], changed.eg[pawn]) == (200, 250)
    assert (await engine.bench(BENCH_DEPTH)).nodes != before
    doubled = next(g.offset for g in p.groups if g.name == "doubled")
    await engine.set_eval_param(doubled, -300, -300)  # fills the pawn cache with other scores
    await engine.bench(BENCH_DEPTH)
    restored = await engine.reset_eval_params()
    assert (restored.mg, restored.eg) == (p.mg, p.eg)
    assert (await engine.bench(BENCH_DEPTH)).nodes == before


@pytest.mark.parametrize(("index", "mg", "eg"), [(429, 1, 1), (-1, 1, 1), (0, 10_001, 0), (0, 0, -10_001)])
async def test_bad_eval_param_values_change_nothing(engine: EngineClient, index: int, mg: int, eg: int) -> None:
    before = await engine.eval_params()
    with pytest.raises(EngineCommandError, match="eval_params"):
        await engine.set_eval_param(index, mg, eg)
    assert await engine.eval_params() == before
