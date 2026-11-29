"""Milestone 3: search — SEE, mates, WAC tactics, MultiPV, leaf traces, TT, allocation discipline."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest

from regence_sdk import BestMove, EngineClient, EngineCommandError
from regence_sdk.fen import mirror_fen
from test_eval_trace import FEN_CORPUS

KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"


async def _legal_moves(engine: EngineClient, fen: str, moves: Sequence[str] = ()) -> set[str]:
    divided = await engine.perft(1, fen, list(moves), divide=True)
    assert divided.moves is not None
    return set(divided.moves)


async def _is_checkmate(engine: EngineClient, fen: str, moves: Sequence[str]) -> bool:
    """Independent of search: no legal moves (movegen) and side to move in check."""
    if await _legal_moves(engine, fen, moves):
        return False
    analysis = await engine.analyse(fen, list(moves), depth=1)
    return analysis.complexity.in_check and not analysis.candidates


# --------------------------------------------------------------------------- SEE
@pytest.mark.parametrize(
    ("fen", "move", "expected"),
    [
        # Undefended pawn.
        ("1k1r4/1pp4p/p7/4p3/8/P5P1/1PP4P/2K1R3 w - - 0 1", "e1e5", 100),
        # Classic exchange: NxP, NxN, RxN, BxR, QxB, QxQ  ->  -220.
        ("1k1r3q/1ppn3p/p4b2/4p3/8/P2N2P1/1PP1R1BP/2K1Q3 w - - 0 1", "d3e5", -220),
        # Pawn takes pawn, pawn recaptures.
        ("4k3/8/2p5/3p4/4P3/8/8/4K3 w - - 0 1", "e4d5", 0),
        # Queen takes a pawn defended by a pawn.
        ("4k3/8/2p5/3p4/8/8/8/3QK3 w - - 0 1", "d1d5", -850),
        # X-ray: the second rook behind the first wins the exchange sequence.
        ("4k3/4r3/8/4p3/8/8/4R3/4R1K1 w - - 0 1", "e2e5", 100),
        # Same without the backing rook: the rook is lost for a pawn.
        ("4k3/4r3/8/4p3/8/8/4R3/6K1 w - - 0 1", "e2e5", -400),
        # The king may not recapture on a square still defended (Bg2 x-rays d5).
        ("8/8/4k3/3p4/8/2N5/6B1/4K3 w - - 0 1", "c3d5", 100),
        # ...but may when it is not defended.
        ("8/8/4k3/3p4/8/2N5/8/4K3 w - - 0 1", "c3d5", -220),
        # En passant capture of an undefended pawn.
        ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6", 100),
        # Quiet queen promotion on an empty, unattacked square.
        ("4k3/1P6/8/8/8/8/8/4K3 w - - 0 1", "b7b8q", 850),
        # Castling is never an exchange.
        ("4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1", "e1g1", 0),
    ],
    ids=[
        "free-pawn",
        "cpw-minus-220",
        "pawn-trade",
        "queen-for-pawn",
        "xray-rooks",
        "no-xray",
        "king-cannot-recapture",
        "king-recaptures",
        "en-passant",
        "promotion",
        "castling",
    ],
)
async def test_see(engine: EngineClient, fen: str, move: str, expected: int) -> None:
    assert await engine.see(move, fen) == expected


async def test_see_rejects_illegal_move(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="illegal move"):
        await engine.see("e2e5")
    assert await engine.see("e2e4") == 0


# --------------------------------------------------------------------------- mates
MATE_IN_TWO_ROOKS = "7k/8/8/8/8/8/R7/1R4K1 w - - 0 1"
MATE_IN_THREE_KQ = "k7/8/8/8/2K5/8/8/1Q6 w - - 0 1"

MATES: list[tuple[str, str, int]] = [
    ("back-rank", "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", 1),
    ("scholar", "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 2 3", 1),
    # Queen on h2: the earlier h1 version gave check with white to move, an impossible position.
    ("kq-edge", "k7/8/1K6/8/8/8/7Q/8 w - - 0 1", 1),
    ("promotion", "k7/2P5/1K6/8/8/8/8/8 w - - 0 1", 1),
    ("smothered", "6rk/6pp/8/6N1/8/8/8/6K1 w - - 0 1", 1),
    ("black-back-rank", "r5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1", 1),
    ("two-rooks", MATE_IN_TWO_ROOKS, 2),
    ("two-rooks-black", mirror_fen(MATE_IN_TWO_ROOKS), 2),
    ("kq-quiet-king-move", "k7/8/8/2K5/8/8/8/1Q6 w - - 0 1", 2),
    ("kq-in-three", MATE_IN_THREE_KQ, 3),
    ("kq-in-three-black", mirror_fen(MATE_IN_THREE_KQ), 3),
]


@pytest.mark.parametrize(("name", "fen", "n"), MATES, ids=[m[0] for m in MATES])
async def test_finds_forced_mate(engine: EngineClient, name: str, fen: str, n: int) -> None:
    best = await engine.go(fen, depth=2 * n + 4)
    final = [i for i in best.info if i.multipv == 1][-1]
    assert final.mate is not None, f"{name}: no mate score ({final})"
    assert 0 < final.mate <= n, f"{name}: mate {final.mate}, expected <= {n}"
    if n <= 2:
        # Mate-in-1/2 values are verified by hand: the engine must report the shortest mate.
        assert final.mate == n
    # The principal variation must actually deliver checkmate (verified by move generation).
    plies = 2 * final.mate - 1
    assert len(final.pv) >= plies
    assert await _is_checkmate(engine, fen, final.pv[:plies]), f"{name}: PV {final.pv[:plies]} is not mate"


async def test_reports_being_mated(engine: EngineClient) -> None:
    # After 1.Kc6 in the KQ position, every black move allows Qb7#.
    best = await engine.go("k7/8/2K5/8/8/8/8/1Q6 b - - 1 1", depth=6)
    assert best.info[-1].mate == -1


async def test_mate_score_survives_aspiration_jump(engine: EngineClient) -> None:
    """Early iterations report centipawns, later ones a mate: the windows must re-search correctly."""
    best = await engine.go(MATE_IN_THREE_KQ, depth=10)
    scores = [(i.score_cp, i.mate) for i in best.info]
    assert scores[0][0] is not None  # depth 1: no mate visible
    assert scores[-1][1] is not None
    assert scores[-1][1] > 0
    note = next(n for n in best.notes if n.startswith("search nodes "))
    researches = int(note.split("aspiration_researches ")[1])
    assert researches >= 1, "the cp -> mate jump must fail high and widen the window"


async def test_stalemate_and_checkmate_roots(engine: EngineClient) -> None:
    assert await _is_checkmate(engine, "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3", [])
    assert not await _is_checkmate(engine, "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", [])  # stalemate
    stale = await engine.go("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", depth=3)
    assert stale.move == "0000"


# --------------------------------------------------------------------------- WAC subset
# Positions from "Win At Chess" (F. Reinfeld, 1958), the classic public tactical test suite.
WAC: list[tuple[str, str, set[str]]] = [
    ("WAC.001", "2rr3k/pp3pp1/1nnqbN1p/3pN3/2pP4/2P3Q1/PPB4P/R4RK1 w - - 0 1", {"g3g6"}),
    ("WAC.002", "8/7p/5k2/5p2/p1p2P2/Pr1pPK2/1P1R3P/8 b - - 0 1", {"b3b2"}),
    ("WAC.003", "5rk1/1ppb3p/p1pb4/6q1/3P1p1r/2P1R2P/PP1BQ1P1/5RKN w - - 0 1", {"e3g3"}),
    ("WAC.004", "r1bq2rk/pp3pbp/2p1p1pQ/7P/3P4/2PB1N2/PP3PPR/2KR4 w - - 0 1", {"h6h7"}),
    ("WAC.005", "5k2/6pp/p1qN4/1p1p4/3P4/2PKP2Q/PP3r2/3R4 b - - 0 1", {"c6c4"}),
    ("WAC.006", "7k/p7/1R5K/6r1/6p1/6P1/8/8 w - - 0 1", {"b6b7"}),
    ("WAC.007", "rnbqkb1r/pppp1ppp/8/4P3/6n1/7P/PPPNPPP1/R1BQKBNR b KQkq - 0 1", {"g4e3"}),
    ("WAC.008", "r4q1k/p2bR1rp/2p2Q1N/5p2/5p2/2P5/PP3PPP/R5K1 w - - 0 1", {"e7f7"}),
    ("WAC.009", "3q1rk1/p4pp1/2pb3p/3p4/6Pr/1PNQ4/P1PB1PP1/4RRK1 b - - 0 1", {"d6h2"}),
    ("WAC.010", "2br2k1/2q3rn/p2NppQ1/2p1P3/Pp5R/4P3/1P3PPP/3R2K1 w - - 0 1", {"h4h7"}),
    ("WAC.011", "r1b1kb1r/3q1ppp/pBp1pn2/8/Np3P2/5B2/PPP3PP/R2Q1RK1 w kq - 0 1", {"f3c6"}),
    ("WAC.012", "4k1r1/2p3r1/1pR1p3/3pP2p/3P2qP/P4N2/1PQ4P/5R1K b - - 0 1", {"g4f3"}),
    ("WAC.013", "5rk1/pp4p1/2n1p2p/2Npq3/2p5/6P1/P3P1BP/R4Q1K w - - 0 1", {"f1f8"}),
    ("WAC.014", "r2rb1k1/pp1q1p1p/2n1p1p1/2bp4/5P2/PP1BPR1Q/1BPN2PP/R5K1 w - - 0 1", {"h3h7"}),
    ("WAC.015", "1R6/1brk2p1/4p2p/p1P1Pp2/P7/6P1/1P4P1/2R3K1 w - - 0 1", {"b8b7"}),
    ("WAC.016", "r4rk1/ppp2ppp/2n5/2bqp3/8/P2PB3/1PP1NPPP/R2Q1RK1 w - - 0 1", {"e2c3"}),
    ("WAC.018", "R7/P4k2/8/8/8/8/r7/6K1 w - - 0 1", {"a8h8"}),
    ("WAC.019", "r1b2rk1/ppbn1ppp/4p3/1QP4q/3P4/N4N2/5PPP/R1B2RK1 w - - 0 1", {"c5c6"}),
    ("WAC.020", "r2qkb1r/1ppb1ppp/p7/4p3/P1Q1P3/2P5/5PPP/R1B2KNR b kq - 0 1", {"d7b5"}),
    ("WAC.021", "5rk1/1b3p1p/pp3p2/3n1N2/1P6/P1qB1PP1/3Q3P/4R1K1 w - - 0 1", {"d2h6"}),
    ("back-rank-deflection", "6k1/5ppp/8/8/8/8/1q3PPP/3R2K1 w - - 0 1", {"d1d8"}),
    # Nc7+ forks king e8 and rook a8.
    ("fork-king-rook", "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1", {"b5c7"}),
    # Nf6+ forks king g8 and queen d7 (the queen also attacks the knight on g4).
    ("fork-king-queen", "6k1/3q4/8/8/6N1/8/8/4K3 w - - 0 1", {"g4f6"}),
    # Ra5+ skewers king e5 and queen h5.
    ("skewer", "8/8/8/4k2q/8/8/8/R5K1 w - - 0 1", {"a1a5"}),
]


async def test_wac_suite_entries_are_legal(engine: EngineClient) -> None:
    for name, fen, solutions in WAC:
        legal = await _legal_moves(engine, fen)
        assert solutions <= legal, f"{name}: solution not legal in FEN"


@pytest.mark.slow
async def test_wac_subset_pass_rate(engine_path: Path) -> None:
    """DoD: >= 80% of the subset solved at 1 s/position (4 engine processes in parallel)."""
    queue: asyncio.Queue[tuple[str, str, set[str]]] = asyncio.Queue()
    for item in WAC:
        queue.put_nowait(item)
    results: dict[str, tuple[bool, str]] = {}

    async def worker() -> None:
        async with EngineClient(engine_path, hash_mb=32) as client:
            while not queue.empty():
                name, fen, solutions = queue.get_nowait()
                await client.new_game()
                best = await client.go(fen, movetime=1000)
                results[name] = (best.move in solutions, best.move)

    await asyncio.gather(*(worker() for _ in range(4)))
    solved = sum(ok for ok, _ in results.values())
    failures = {k: v[1] for k, v in results.items() if not v[0]}
    rate = solved / len(WAC)
    print(f"\nWAC subset: {solved}/{len(WAC)} = {rate:.0%}; failures: {failures}")
    assert rate >= 0.80, f"solved {solved}/{len(WAC)}; failures: {failures}"


# --------------------------------------------------------------------------- MultiPV & leaf traces
async def test_multipv_lines_are_distinct_sorted_and_legal(engine: EngineClient) -> None:
    analysis = await engine.analyse(KIWIPETE, depth=7, multipv=5)
    moves = [c.move for c in analysis.candidates]
    assert len(moves) == 5
    assert len(set(moves)) == 5
    scores = [c.normalized_cp for c in analysis.candidates]
    assert scores == sorted(scores, reverse=True)
    for c in analysis.candidates:
        assert c.pv[0] == c.move
        assert c.depth == analysis.depth == 7
        # Every PV must be a legal sequence from the root.
        await engine.set_position(KIWIPETE, c.pv)


async def test_multipv_via_go_reports_each_line(engine: EngineClient) -> None:
    best = await engine.go(KIWIPETE, depth=5, multipv=3)
    last_depth = [i for i in best.info if i.depth == 5]
    assert [i.multipv for i in last_depth] == [1, 2, 3]
    assert best.move == last_depth[0].pv[0]


async def test_multipv_larger_than_legal_moves_is_clamped(engine: EngineClient) -> None:
    analysis = await engine.analyse("k7/8/1K6/8/8/8/8/7R b - - 0 1", depth=4, multipv=10)
    legal = await _legal_moves(engine, "k7/8/1K6/8/8/8/8/7R b - - 0 1")
    assert {c.move for c in analysis.candidates} == legal


async def test_leaf_trace_is_the_position_at_the_end_of_the_pv(engine: EngineClient) -> None:
    analysis = await engine.analyse(KIWIPETE, depth=6, multipv=3, traces=True)
    for c in analysis.candidates:
        assert c.leaf_trace is not None
        assert c.static_trace is not None
        await engine.set_position(KIWIPETE, c.pv)
        assert c.leaf_trace.fen == await engine.current_fen()
        await engine.set_position(KIWIPETE, [c.move])
        assert c.static_trace.fen == await engine.current_fen()


async def test_quiescence_resolves_hanging_capture(engine: EngineClient) -> None:
    # White to move can win the undefended queen; even a depth-1 search must see it.
    best = await engine.go("4k3/8/8/3q4/8/8/8/3RK3 w - - 0 1", depth=1)
    assert best.move == "d1d5"
    # Black to move: the queen escapes, the score must not show it as lost.
    escape = await engine.go("4k3/8/8/3q4/8/8/8/3RK3 b - - 0 1", depth=2)
    final = escape.info[-1]
    assert final.score_cp is not None
    assert final.score_cp > 300  # queen vs rook (~+455 at phase 6)


# --------------------------------------------------------------------------- TT & allocation discipline
async def test_transposition_table_reuse_reduces_nodes(engine: EngineClient) -> None:
    first = await engine.go(KIWIPETE, depth=9)
    second = await engine.go(KIWIPETE, depth=9)
    n1, n2 = first.info[-1].nodes, second.info[-1].nodes
    assert n1 is not None
    assert n2 is not None
    assert n2 < n1 / 2, f"TT gave no reuse: {n1} -> {n2}"


async def test_hot_loop_does_not_allocate(engine: EngineClient) -> None:
    """Heap allocations must scale with iterations (root bookkeeping), not with nodes."""
    depth = 12  # deep enough for more than 100k nodes with the M9 pruning (190k)
    await engine.set_position(KIWIPETE)
    before = await engine.allocations()
    best = await engine.go(KIWIPETE, depth=depth)
    after = await engine.allocations()
    nodes = best.info[-1].nodes
    assert nodes is not None
    assert nodes > 100_000
    allocs = after - before
    per_iteration = allocs / depth
    print(f"\nallocations: {allocs} for {nodes} nodes ({per_iteration:.0f} per iteration)")
    assert per_iteration < 300, f"{allocs} allocations in a {depth}-ply search"
    assert allocs / nodes < 0.002


async def test_long_game_history_does_not_break_search(engine: EngineClient) -> None:
    # 300 plies of knight shuffling: deep board history before the search starts.
    shuffle = ["g1f3", "g8f6", "f3g1", "f6g8"] * 75
    best = await engine.go(None, shuffle, depth=6)
    assert best.move != "0000"


async def test_search_does_not_depend_on_earlier_searches(engine: EngineClient) -> None:
    """The pawn-structure cache survives `ucinewgame` (it is a pure function of the pawn sets), so after
    `ucinewgame` every search must be exactly what a fresh engine computes, whatever was searched before:
    the 50 M2 positions are searched in order and then in reverse, and both passes must agree node for node."""

    def signature(result: BestMove) -> tuple[str, int | None, int | None, int | None, list[str]]:
        last = result.info[-1]
        return result.move, last.score_cp, last.mate, last.nodes, last.pv

    first: dict[str, tuple[str, int | None, int | None, int | None, list[str]]] = {}
    for fen in FEN_CORPUS:
        await engine.new_game()
        first[fen] = signature(await engine.go(fen, depth=6))
    for fen in reversed(FEN_CORPUS):
        await engine.new_game()
        assert signature(await engine.go(fen, depth=6)) == first[fen], fen


# --------------------------------------------------------------------------- Lazy SMP (M9)
SMP_THREADS = 4


@pytest.mark.parametrize(("name", "fen", "n"), MATES, ids=[m[0] for m in MATES])
async def test_lazy_smp_finds_forced_mate(engine: EngineClient, name: str, fen: str, n: int) -> None:
    await engine.set_option("Threads", SMP_THREADS)
    best = await engine.go(fen, depth=2 * n + 4)
    final = [i for i in best.info if i.multipv == 1][-1]
    assert final.mate is not None, f"{name}: no mate score ({final})"
    assert 0 < final.mate <= n, f"{name}: mate {final.mate}, expected <= {n}"
    plies = 2 * final.mate - 1
    assert await _is_checkmate(engine, fen, final.pv[:plies]), f"{name}: PV {final.pv[:plies]} is not mate"


async def test_lazy_smp_infinite_search_stops_at_once(engine: EngineClient) -> None:
    await engine.set_option("Threads", SMP_THREADS)
    await engine.go_infinite(KIWIPETE)
    await asyncio.sleep(0.3)
    loop = asyncio.get_running_loop()
    start = loop.time()
    best = await engine.stop()
    assert loop.time() - start < 0.5
    assert best.move != "0000"


async def test_lazy_smp_survives_many_short_searches(engine: EngineClient) -> None:
    """Helpers are started and joined for every `go`; none may hang, crash or leak a running thread."""
    await engine.set_option("Threads", SMP_THREADS)
    for i, fen in enumerate(FEN_CORPUS[:30]):
        best = await (engine.go(fen, depth=5) if i % 2 else engine.go(fen, movetime=30))
        assert best.move != "0000"
    await engine.new_game()
    assert (await engine.go(KIWIPETE, depth=6)).move != "0000"


async def test_threads_leave_bench_and_coaching_deterministic(engine: EngineClient) -> None:
    """`bench` and `analyze_move` stay single-threaded: their output does not depend on `Threads`."""
    single_bench = await engine.bench(depth=7)
    single_move = await engine.analyze_move("e1g1", KIWIPETE, depth=6, multipv=3)
    await engine.set_option("Threads", SMP_THREADS)
    await engine.new_game()
    assert (await engine.bench(depth=7)).nodes == single_bench.nodes
    threaded_move = await engine.analyze_move("e1g1", KIWIPETE, depth=6, multipv=3)
    assert threaded_move.candidates == single_move.candidates
    assert threaded_move.delta_trace == single_move.delta_trace
    assert threaded_move.nodes == single_move.nodes
