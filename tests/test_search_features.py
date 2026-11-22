"""M9: switches for single search techniques (ARCHITECTURE §4, "Feature switches").

Every switch must control its technique: turning a pruning off makes fixed-depth searches bigger, and the
conditions under which a technique may act (singular extensions from depth 8, no null move without pieces) hold.
"""

from __future__ import annotations

import pytest

from regence_sdk import EngineClient, EngineCommandError

FEATURES = ["rfp", "nmp", "iir", "se", "lmp", "futility", "see_pruning", "lmr", "correction", "aspiration"]
PRUNINGS = ["rfp", "nmp", "iir", "lmp", "futility", "see_pruning", "lmr"]  # off => more nodes at a fixed depth
POSITIONS = [
    "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4",
    "r1bq1rk1/pp2bppp/2n1pn2/2pp4/2PP4/2N1PN2/PP2BPPP/R2QKB1R w KQ - 0 8",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "8/5pk1/6p1/8/3R4/6P1/5PK1/3r4 w - - 0 1",
]
PAWN_ENDING = "8/2k5/3p4/p2P1p2/P2P1P2/8/3K4/8 w - - 0 1"  # no pieces: null move must never be tried
DEPTH = 9


async def _nodes(engine: EngineClient, features: str, depth: int = DEPTH, fens: list[str] = POSITIONS) -> int:
    await engine.set_option("SearchFeatures", features)
    total = 0
    for fen in fens:
        await engine.new_game()
        best = await engine.go(fen, depth=depth)
        nodes = best.info[-1].nodes
        assert nodes is not None
        total += nodes
    return total


async def test_all_is_the_default_and_bench_ignores_the_option(engine: EngineClient) -> None:
    default = await _nodes(engine, "all")
    await engine.new_game()
    bench = (await engine.bench(6)).nodes
    await engine.set_option("SearchFeatures", "none")
    assert (await engine.bench(6)).nodes == bench  # bench always runs with every switch on
    assert await _nodes(engine, "none,+rfp,+nmp,+iir,+se,+lmp,+futility,+see_pruning,+lmr,+correction,+aspiration") == (
        default
    )


@pytest.mark.parametrize("feature", PRUNINGS)
async def test_each_pruning_prunes(engine: EngineClient, feature: str) -> None:
    on = await _nodes(engine, "all")
    off = await _nodes(engine, f"all,-{feature}")
    assert off > on, f"{feature}: {on} nodes with it, {off} without"


@pytest.mark.parametrize("feature", ["se", "correction", "aspiration"])
async def test_each_other_switch_changes_the_search(engine: EngineClient, feature: str) -> None:
    assert await _nodes(engine, f"all,-{feature}") != await _nodes(engine, "all")


async def test_singular_extensions_start_at_depth_8(engine: EngineClient) -> None:
    # Up to depth 7 no node has depth >= 8 (only check extensions could, and these positions give none early).
    shallow = 7
    assert await _nodes(engine, "all,-se", shallow) == await _nodes(engine, "all", shallow)
    assert await _nodes(engine, "all,-se") != await _nodes(engine, "all")


async def test_no_null_move_without_pieces(engine: EngineClient) -> None:
    fens = [PAWN_ENDING]
    assert await _nodes(engine, "all,-nmp", 14, fens) == await _nodes(engine, "all", 14, fens)


async def test_tactics_survive_every_switch_combination_of_note(engine: EngineClient) -> None:
    mate_in_2 = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"  # Qxf7#
    for features in ["all", "none", "all,-se", "all,-nmp,-rfp", "all,-lmr,-lmp,-futility"]:
        await engine.set_option("SearchFeatures", features)
        await engine.new_game()
        best = await engine.go(mate_in_2, depth=6)
        assert best.move == "h5f7", features


@pytest.mark.parametrize("value", ["bogus", "all,-nmpx", "all,,-se", "-", "+", "all -se"])
async def test_bad_values_are_errors_and_change_nothing(engine: EngineClient, value: str) -> None:
    before = await _nodes(engine, "all,-lmr", 6)
    with pytest.raises(EngineCommandError, match="SearchFeatures"):
        await engine.set_option("SearchFeatures", value)
    await engine.new_game()
    total = 0
    for fen in POSITIONS:
        await engine.new_game()
        best = await engine.go(fen, depth=6)
        assert best.info[-1].nodes is not None
        total += best.info[-1].nodes
    assert total == before


async def test_setting_the_option_clears_what_the_search_learnt(engine: EngineClient) -> None:
    fen = POSITIONS[1]
    await engine.set_option("SearchFeatures", "all")
    await engine.new_game()
    first = (await engine.go(fen, depth=DEPTH)).info[-1].nodes
    again = (await engine.go(fen, depth=DEPTH)).info[-1].nodes
    assert again != first  # the TT and histories of the first search are reused
    await engine.set_option("SearchFeatures", "all")
    assert (await engine.go(fen, depth=DEPTH)).info[-1].nodes == first
