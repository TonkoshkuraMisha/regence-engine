"""Milestone 4: coaching and personality UCI extensions (`analyze_move`, `set_personality`)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from regence_sdk import EngineClient, EngineCommandError
from regence_sdk.engine_client import NO_WINDOW_FLAGS
from regence_sdk.schemas import TERM_NAMES, AnalyzeMoveResult, Complexity, EvalTrace, PersonalityEcho

GREEK_GIFT = "r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8"
TAL: dict[str, Any] = {
    "name": "tal_test",
    "weights": {"material": 60, "threats": 150, "mobility": 140},
    "ks_own": 60,
    "ks_enemy": 250,
}

# (fen, played move): best moves, blunders, both colours, special moves, forced and mating moves.
ANALYZE_CASES: list[tuple[str, str]] = [
    ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "e2e4"),
    ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "g2g4"),
    ("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "d1h5"),
    ("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3", "f3e5"),
    ("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 2", "d8d6"),
    ("r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/2N2N2/PPPP1PPP/R1BQK2R w KQkq - 6 5", "e1g1"),
    ("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", "e5f6"),
    ("8/P6k/8/8/8/8/6K1/8 w - - 0 1", "a7a8q"),
    ("8/P6k/8/8/8/8/6K1/8 w - - 0 1", "a7a8n"),
    ("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "d1d8"),
    ("4k3/8/4p3/3p4/8/8/8/3QK3 w - - 0 1", "d1d5"),
    ("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", "h5f7"),
    ("k7/8/8/8/8/8/1q6/K7 w - - 0 1", "a1b2"),
    (GREEK_GIFT, "d3h7"),
]

_POPEN_FLAGS = NO_WINDOW_FLAGS


def _expected_complexity(c: Complexity) -> float:
    """ARCHITECTURE.md §5.2, computed independently of the engine."""
    tau = min(1.0, (c.captures + c.checks) / 8)
    h = min(1.0, c.hanging / 2)
    kappa = min(1.0, c.king_attack_units / 30)
    chi = 1.0 if c.in_check else 0.0
    g = 0.0 if c.best_gap_cp is None else min(1.0, max(0, c.best_gap_cp) / 300)
    b = min(1.0, c.legal_moves / 40)
    return min(1.0, max(0.0, 0.25 * tau + 0.20 * h + 0.15 * kappa + 0.10 * chi + 0.25 * g + 0.05 * b))


def _sigma(side: str) -> int:
    return 1 if side == "white" else -1


def _assert_delta_exact(r: AnalyzeMoveResult) -> None:
    s = _sigma(r.side_to_move)
    assert r.delta_trace.perspective == r.side_to_move
    assert set(r.delta_trace.terms) == set(TERM_NAMES)
    for term in TERM_NAMES:
        expected = s * (r.played_leaf_trace.terms[term].cp - r.best_leaf_trace.terms[term].cp)
        assert r.delta_trace.terms[term] == expected, term
    assert r.delta_trace.total == sum(r.delta_trace.terms.values())
    assert r.delta_trace.total == s * (r.played_leaf_trace.total - r.best_leaf_trace.total)


def _assert_trace_consistent(tr: EvalTrace) -> None:
    assert tr.total == sum(t.cp for t in tr.terms.values())


async def _raw_command(engine: EngineClient, line: str, keyword: str) -> str:
    """Sends one raw line and returns the reply payload (raises EngineCommandError on `error`)."""
    async with engine._lock:
        await engine._send(line)
        lines = await engine._read_until(lambda ln: ln.startswith(keyword + " "), 30.0)
    return lines[-1][len(keyword) + 1 :]


# --------------------------------------------------------------------------- analyze_move
@pytest.mark.parametrize(("fen", "move"), ANALYZE_CASES)
async def test_analyze_move_schema_round_trip_and_invariants(engine: EngineClient, fen: str, move: str) -> None:
    r = await engine.analyze_move(move, fen, depth=6, multipv=3)

    # Schema round trip: the model re-validates from its own JSON without loss.
    assert AnalyzeMoveResult.model_validate_json(r.model_dump_json()) == r

    divided = await engine.perft(1, fen, divide=True)
    assert divided.moves is not None
    assert r.fen == fen
    assert r.move == move
    assert r.legal_moves == len(divided.moves)
    assert r.multipv == len(r.candidates) == min(3, r.legal_moves)
    assert r.depth >= 1
    assert r.nodes > 0
    assert r.played.move == move
    assert r.played.pv[0] == move
    assert r.best.move == r.best.pv[0]
    assert all(c.move in divided.moves for c in r.candidates)
    if r.best.move == r.candidates[0].move:
        assert r.best == r.candidates[0]
    else:
        # Promoted by the forced-move search.
        assert r.is_best
        assert r.best.move == move
    assert r.is_best == (r.best.move == move)
    assert r.delta_cp == max(0, r.best.normalized_cp - r.played.normalized_cp)
    if r.is_best:
        assert r.delta_cp == 0
        assert r.played_leaf_trace == r.best_leaf_trace
    for tr in (r.root_trace, r.best_leaf_trace, r.played_leaf_trace):
        _assert_trace_consistent(tr)
    assert r.root_trace.fen == fen
    _assert_delta_exact(r)
    assert r.complexity.score == pytest.approx(_expected_complexity(r.complexity), abs=1e-4)


async def test_analyze_move_blunder_delta_is_material(engine: EngineClient) -> None:
    # Qxd5?? exd5: the queen is lost to a pawn recapture.
    fen = "4k3/8/4p3/3p4/8/8/8/3QK3 w - - 0 1"
    r = await engine.analyze_move("d1d5", fen, depth=6, multipv=2)
    assert not r.is_best
    assert r.delta_cp >= 600
    assert r.delta_trace.terms["material"] <= -600
    assert min(r.delta_trace.terms, key=lambda t: r.delta_trace.terms[t]) == "material"
    # The played line's quiet leaf has the queen gone and the recapture made.
    assert r.played_leaf_trace.feature("queens", "white") == 0


async def test_analyze_move_leaf_is_quiet_even_at_depth_1(engine: EngineClient) -> None:
    # At depth 1 the leaf must still include the pawn recapture after Qxd5:
    # tracing the position right after the capture would show a queen up.
    fen = "4k3/8/4p3/3p4/8/8/8/3QK3 w - - 0 1"
    r = await engine.analyze_move("d1d5", fen, depth=1, multipv=1)
    assert r.played_leaf_trace.feature("queens", "white") == 0
    assert r.played_leaf_trace.feature("pawns", "black") == 1


async def test_analyze_move_black_mover_sign(engine: EngineClient) -> None:
    # The black queen on d5 is attacked by Nc3; ...Qxd2+?? gives it up for a pawn.
    fen = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"
    r = await engine.analyze_move("d5d2", fen, depth=6, multipv=1)
    assert r.side_to_move == "black"
    assert r.delta_trace.perspective == "black"
    assert r.delta_trace.terms["material"] < -600  # negative = worse for the mover (black)
    _assert_delta_exact(r)


async def test_analyze_move_best_move_has_zero_delta(engine: EngineClient) -> None:
    fen = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"  # Rd8# is the only mate in 1
    r = await engine.analyze_move("d1d8", fen, depth=4, multipv=3)
    assert r.is_best
    assert r.best.mate == 1
    assert r.delta_cp == 0
    assert all(v == 0 for v in r.delta_trace.terms.values())
    assert r.delta_trace.total == 0


async def test_analyze_move_missed_mate(engine: EngineClient) -> None:
    fen = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
    r = await engine.analyze_move("h2h3", fen, depth=4, multipv=2)
    assert not r.is_best
    assert r.best.mate == 1
    assert r.played.mate is None
    assert r.delta_cp >= 1000


async def test_analyze_move_single_legal_move(engine: EngineClient) -> None:
    fen = "k7/8/8/8/8/8/1q6/K7 w - - 0 1"  # Qb2+: Kxb2 is the only legal move
    r = await engine.analyze_move("a1b2", fen, depth=4, multipv=4)
    assert r.legal_moves == 1
    assert r.multipv == 1
    assert r.complexity.in_check
    assert r.complexity.best_gap_cp is None
    assert r.is_best


async def test_analyze_move_movetime(engine: EngineClient) -> None:
    r = await engine.analyze_move("e2e4", None, movetime=300, multipv=2)
    assert r.depth >= 3
    assert r.time_ms >= 250


@pytest.mark.parametrize(
    "line",
    [
        "analyze_move",
        "analyze_move move",
        "analyze_move move e2e5",
        "analyze_move move zz99",
        "analyze_move move e2e4 depth",
        "analyze_move move e2e4 depth x",
        "analyze_move move e2e4 depth -1",
        "analyze_move move e2e4 colour white",
        "analyze_move e2e4",
    ],
)
async def test_analyze_move_rejects_bad_input(engine: EngineClient, line: str) -> None:
    with pytest.raises(EngineCommandError) as exc:
        await _raw_command(engine, line, "analyze_move")
    assert exc.value.command == "analyze_move"
    await engine.is_ready()  # the pipe stays in sync


async def test_analyze_move_on_mated_root_is_an_error(engine: EngineClient) -> None:
    await engine.set_position("rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3")  # Fool's mate
    with pytest.raises(EngineCommandError, match="no legal moves"):
        await _raw_command(engine, "analyze_move move e1f2 depth 2", "analyze_move")


async def test_analyze_move_uses_neutral_personality_and_restores_it(engine_path: Path) -> None:
    fen = GREEK_GIFT
    async with EngineClient(engine_path, hash_mb=16) as neutral:
        reference = await neutral.analyze_move("f3g5", fen, depth=7, multipv=3)
    async with EngineClient(engine_path, hash_mb=16) as styled:
        echo = await styled.set_personality(TAL)
        r = await styled.analyze_move("f3g5", fen, depth=7, multipv=3)
        assert await styled.set_personality({}) == echo  # personality restored afterwards
        assert (await styled.go(fen, depth=8)).move == "d3h7"
    # Deterministic and objective: identical to a neutral engine except timing.
    assert r.model_copy(update={"time_ms": 0}) == reference.model_copy(update={"time_ms": 0})


@pytest.mark.timing
async def test_analyze_move_reply_arrives_without_buffering(engine_path: Path) -> None:
    """The reply line must reach the reader within 50 ms of the engine finishing its searches."""
    proc = await asyncio.create_subprocess_exec(
        str(engine_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=16 * 1024 * 1024,
        creationflags=_POPEN_FLAGS,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    try:
        proc.stdin.write(b"isready\n")
        await proc.stdin.drain()
        assert (await asyncio.wait_for(proc.stdout.readline(), 10)).strip() == b"readyok"
        for movetime in (200, 400):
            command = f"analyze_move move e2e4 movetime {movetime} multipv 3\n"
            sent = time.perf_counter()
            proc.stdin.write(command.encode())
            await proc.stdin.drain()
            raw = await asyncio.wait_for(proc.stdout.readline(), 10)
            elapsed_ms = (time.perf_counter() - sent) * 1000
            assert raw.startswith(b"analyze_move {")
            payload = json.loads(raw[len(b"analyze_move ") :])
            assert elapsed_ms - payload["time_ms"] < 50, (elapsed_ms, payload["time_ms"])
    finally:
        proc.stdin.write(b"quit\n")
        await proc.stdin.drain()
        await asyncio.wait_for(proc.wait(), 10)


# --------------------------------------------------------------------------- complexity
async def test_analysis_complexity_matches_formula(engine: EngineClient) -> None:
    for fen in (GREEK_GIFT, ANALYZE_CASES[2][0], "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"):
        a = await engine.analyse(fen, depth=5, multipv=3)
        root = a.root_trace
        assert a.complexity.king_attack_units == max(
            root.feature("king_attack_units", "white"), root.feature("king_attack_units", "black")
        )
        assert a.complexity.score == pytest.approx(_expected_complexity(a.complexity), abs=1e-4)


async def test_complexity_kappa_contributes(engine: EngineClient) -> None:
    # Heavy pressure on the black king (Qh5, Bd3, Ng5 aimed at h7).
    fen = "r1bq1rk1/pppn1ppp/4p3/3pP1NQ/1b1P4/2NB4/PPP2PPP/R1B1K2R w KQ - 0 9"
    a = await engine.analyse(fen, depth=3, multipv=1)
    assert a.complexity.king_attack_units > 0
    assert a.complexity.best_gap_cp is None
    without_kappa = _expected_complexity(a.complexity.model_copy(update={"king_attack_units": 0}))
    assert a.complexity.score > without_kappa


# --------------------------------------------------------------------------- set_personality
DEFAULT_ECHO: dict[str, Any] = {
    "name": "neutral",
    "weights": dict.fromkeys(TERM_NAMES, 100),
    "ks_own": 100,
    "ks_enemy": 100,
    "contempt": 0,
    "bot": {"enabled": False, "target_elo": 3200, "temperature": 10, "multipv": 6, "seed": 0},
}


async def test_set_personality_empty_object_echoes_defaults(engine: EngineClient) -> None:
    raw = await _raw_command(engine, "set_personality json {}", "personality")
    assert json.loads(raw) == DEFAULT_ECHO
    assert " " not in raw  # compact single-line JSON
    assert PersonalityEcho.model_validate_json(raw).model_dump() == DEFAULT_ECHO


async def test_set_personality_partial_updates_merge(engine: EngineClient) -> None:
    first = await engine.set_personality({"name": "tal", "weights": {"material": 85}, "ks_enemy": 170})
    second = await engine.set_personality({"contempt": 25, "bot": {"enabled": True, "seed": 7}})
    assert second.name == "tal"
    assert second.weights["material"] == 85
    assert second.weights["psqt"] == 100
    assert second.ks_enemy == 170
    assert second.contempt == 25
    assert second.bot.enabled is True
    assert second.bot.seed == 7
    assert second.bot.target_elo == 3200
    assert first.contempt == 0


async def test_set_personality_spec_example(engine: EngineClient) -> None:
    example = {
        "name": "tal_attacker",
        "weights": {
            "material": 85,
            "psqt": 100,
            "pawn_structure": 70,
            "mobility": 140,
            "threats": 150,
            "space_and_outposts": 110,
            "tempo": 120,
        },
        "ks_own": 60,
        "ks_enemy": 170,
        "contempt": 25,
        "bot": {"enabled": False, "target_elo": 2600, "temperature": 18, "multipv": 6, "seed": 0},
    }
    echo = await engine.set_personality(example)
    expected = json.loads(json.dumps(example))
    expected["weights"]["king_safety"] = 100
    assert echo.model_dump() == expected


async def test_set_personality_and_setoption_share_state(engine: EngineClient) -> None:
    await engine.set_options(
        {"Aggression": 180, "Caution": 70, "W_KingSafety": 90, "BotMode": "true", "TargetElo": 1500}
    )
    echo = await engine.set_personality({})
    assert echo.ks_enemy == 180
    assert echo.ks_own == 70
    assert echo.weights["king_safety"] == 90
    assert echo.bot.enabled is True
    assert echo.bot.target_elo == 1500


async def test_set_personality_accepts_unicode_escapes_and_whitespace(engine: EngineClient) -> None:
    echo = await engine.set_personality('{ "name" : "\\u0054al" ,\t"ks_own" : 0 }')
    assert echo.name == "Tal"
    assert echo.ks_own == 0


@pytest.mark.parametrize(
    "payload",
    [
        "{",
        "",
        "[1]",
        "null",
        '{"weights":{"material":100,}}',
        '{"foo":1}',
        '{"weights":{"king":100}}',
        '{"bot":{"elo":1500}}',
        '{"contempt":"x"}',
        '{"contempt":1.5}',
        '{"contempt":1e2}',
        '{"contempt":100.0}',
        '{"ks_own":401}',
        '{"ks_enemy":-1}',
        '{"contempt":501}',
        '{"bot":{"multipv":0}}',
        '{"bot":{"target_elo":399}}',
        '{"bot":{"seed":2147483648}}',
        '{"bot":{"enabled":1}}',
        '{"bot":true}',
        '{"weights":[100]}',
        '{"name":""}',
        '{"name":"a b"}',
        '{"name":"\\u00e9"}',
        '{"name":"\\ud800"}',
        '{"ks_own":1,"ks_own":2}',
        "{} x",
        '{"name":"unterminated}',
        '{"name":"bad\\q"}',
        '{"ks_own":01}',
        '{"ks_own":99999999999999999999999}',
        '{"a":' * 40 + "1" + "}" * 40,
    ],
)
async def test_set_personality_rejects_invalid_json_atomically(engine: EngineClient, payload: str) -> None:
    await engine.set_personality({"name": "keep", "ks_own": 150})
    with pytest.raises(EngineCommandError) as exc:
        await _raw_command(engine, f"set_personality json {payload}", "personality")
    assert exc.value.command == "set_personality"
    after = await engine.set_personality({})
    assert after.name == "keep"
    assert after.ks_own == 150


async def test_set_personality_partially_valid_object_changes_nothing(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="contempt"):
        await engine.set_personality('{"ks_own":150,"weights":{"material":50},"contempt":9999}')
    assert (await engine.set_personality({})).model_dump() == DEFAULT_ECHO


async def test_parser_errors_report_byte_offset(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="offset 18"):
        await engine.set_personality('{"weights":{"mat" 1}}')


@pytest.mark.parametrize("line", ["set_personality", "set_personality {}", "set_personality yaml {}"])
async def test_set_personality_requires_json_keyword(engine: EngineClient, line: str) -> None:
    with pytest.raises(EngineCommandError):
        await _raw_command(engine, line, "personality")
    await engine.is_ready()


async def test_weighted_eval_follows_set_personality(engine: EngineClient) -> None:
    fen = "r1bqkbnr/pppp1ppp/2n5/4p3/3PP3/5N2/PPP2PPP/RNBQKB1R b KQkq - 0 3"
    neutral = await engine.eval_json(fen, weighted=True)
    await engine.set_personality({"weights": {"material": 0, "psqt": 200}})
    weighted = await engine.eval_json(fen, weighted=True)
    assert weighted.terms["material"].cp == 0
    # Doubling is exact per colour and phase; tapering may round the doubled sum by 1 cp.
    assert abs(weighted.terms["psqt"].cp - 2 * neutral.terms["psqt"].cp) <= 1
    assert weighted.terms["mobility"].cp == neutral.terms["mobility"].cp


async def test_hot_swap_changes_bestmove_in_style_sensitive_position(engine: EngineClient) -> None:
    # Greek gift: at depth 8 the neutral engine plays a quiet move (which one depends on move ordering; it
    # sees the sacrifice only from depth 9-10), the attacker sacrifices on h7, and swapping back restores
    # the neutral choice.
    neutral = (await engine.go(GREEK_GIFT, depth=8)).move
    assert neutral != "d3h7"
    await engine.set_personality(TAL)
    assert (await engine.go(GREEK_GIFT, depth=8)).move == "d3h7"
    await engine.set_personality(DEFAULT_ECHO)
    assert (await engine.go(GREEK_GIFT, depth=8)).move == neutral


async def test_hot_swap_invalidates_transposition_table(engine_path: Path) -> None:
    """After a swap, a search is node-for-node identical to a fresh process with that personality."""
    fen = GREEK_GIFT
    async with EngineClient(engine_path, hash_mb=16) as fresh:
        await fresh.set_personality(TAL)
        expected = await fresh.go(fen, depth=8)
    async with EngineClient(engine_path, hash_mb=16) as swapped:
        await swapped.go(fen, depth=8)  # fills the TT with neutral scores
        await swapped.set_personality(TAL)
        got = await swapped.go(fen, depth=8)
    assert got.move == expected.move
    # "search nodes N aspiration_researches K": identical node counts mean an identical search tree.
    assert [n for n in got.notes if n.startswith("search nodes")] == [
        n for n in expected.notes if n.startswith("search nodes")
    ]
    assert any(n.startswith("search nodes") for n in got.notes)


@pytest.mark.parametrize(
    "change",
    [{"weights": {"mobility": 120}}, {"ks_own": 90}, {"ks_enemy": 130}, {"contempt": 25}],
    ids=["weight", "ks_own", "ks_enemy", "contempt"],
)
async def test_each_score_field_invalidates_the_table(engine_path: Path, change: dict[str, Any]) -> None:
    """Every field that enters the evaluation or the draw score clears the TT on its own."""
    fen = GREEK_GIFT
    async with EngineClient(engine_path, hash_mb=16) as fresh:
        await fresh.set_personality(change)
        expected = await fresh.go(fen, depth=8)
    async with EngineClient(engine_path, hash_mb=16) as swapped:
        await swapped.go(fen, depth=8)
        await swapped.set_personality(change)
        got = await swapped.go(fen, depth=8)
    assert _search_nodes(got.notes) == _search_nodes(expected.notes)


def _search_nodes(notes: list[str]) -> list[str]:
    found = [n for n in notes if n.startswith("search nodes")]
    assert found
    return found


async def test_setting_an_equal_personality_keeps_the_table(engine_path: Path) -> None:
    """Only fields that change search scores invalidate the TT; a no-op swap (or a new name) keeps it."""
    fen = GREEK_GIFT
    async with EngineClient(engine_path, hash_mb=16) as plain:
        await plain.set_personality(TAL)
        await plain.go(fen, depth=8)
        expected = await plain.go(fen, depth=8)
    async with EngineClient(engine_path, hash_mb=16) as reset:
        await reset.set_personality(TAL)
        await reset.go(fen, depth=8)
        await reset.set_personality(TAL)
        await reset.set_personality({"name": "renamed"})
        got = await reset.go(fen, depth=8)
    assert _search_nodes(got.notes) == _search_nodes(expected.notes)


ANALYSIS_SEQUENCE = [
    ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "e2e4"),
    ("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "e7e5"),
    ("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "g1f3"),
    ("rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2", "b8c6"),
]


async def test_consecutive_analyses_reuse_the_table(engine_path: Path) -> None:
    """Coaching a game move by move must not start every analysis from an empty TT (the swap to the
    neutral personality and back is a no-op for a neutral engine)."""
    fen, move = GREEK_GIFT, "f3g5"
    async with EngineClient(engine_path, hash_mb=16) as fresh:
        cold = await fresh.analyze_move(move, fen, depth=10, multipv=3)
    async with EngineClient(engine_path, hash_mb=16) as client:
        first = await client.analyze_move(move, fen, depth=10, multipv=3)
        second = await client.analyze_move(move, fen, depth=10, multipv=3)
        await client.new_game()  # the documented way to get a history-independent result
        after_reset = await client.analyze_move(move, fen, depth=10, multipv=3)
    assert after_reset.model_copy(update={"time_ms": 0}) == cold.model_copy(update={"time_ms": 0})
    assert first.model_copy(update={"time_ms": 0}) == cold.model_copy(update={"time_ms": 0})
    # Searches are deterministic, so any saving proves the table survived the swap (measured 2026-11-23: 16 % fewer
    # here; MultiPV by exclusion and the forced played-move search overwrite much of what a repeat could reuse).
    assert second.nodes < first.nodes, (first.nodes, second.nodes)
    assert second.best.move == first.best.move


async def test_analysis_does_not_disturb_a_styled_engine(engine_path: Path) -> None:
    """An engine with a style keeps its own table and histories through an analysis (ARCHITECTURE §4): its next
    search is node-for-node the one it would have made without the analysis in between."""
    fen = GREEK_GIFT
    async with EngineClient(engine_path, hash_mb=16) as plain:
        await plain.set_personality(TAL)
        await plain.go(fen, depth=8)
        expected = await plain.go(fen, depth=8)
    async with EngineClient(engine_path, hash_mb=16) as coached:
        await coached.set_personality(TAL)
        await coached.go(fen, depth=8)
        await coached.analyze_move("f3g5", fen, depth=7, multipv=3)
        got = await coached.go(fen, depth=8)
    assert _search_nodes(got.notes) == _search_nodes(expected.notes)


async def test_styled_engine_analyses_like_a_neutral_one(engine_path: Path) -> None:
    """The analyses of an engine with a style share one neutral table and histories of their own, so a sequence
    of them (with moves played in between) gives exactly the results of a neutral engine, warm table included."""
    fen, move = GREEK_GIFT, "f3g5"
    async with EngineClient(engine_path, hash_mb=16) as neutral:
        expected = [await neutral.analyze_move(move, fen, depth=8, multipv=3) for _ in range(2)]
    async with EngineClient(engine_path, hash_mb=16) as styled:
        await styled.set_personality(TAL)
        got = []
        for _ in range(2):
            await styled.go(fen, depth=6)
            got.append(await styled.analyze_move(move, fen, depth=8, multipv=3))
    assert [r.model_copy(update={"time_ms": 0}) for r in got] == [r.model_copy(update={"time_ms": 0}) for r in expected]
    assert got[1].nodes < got[0].nodes


async def test_new_game_and_hash_drop_the_analysis_context(engine_path: Path) -> None:
    """After `ucinewgame` or a `Hash` change a styled engine's analysis starts cold again, like its first one."""
    fen, move = GREEK_GIFT, "f3g5"
    async with EngineClient(engine_path, hash_mb=16) as styled:
        await styled.set_personality(TAL)
        first = (await styled.analyze_move(move, fen, depth=8, multipv=3)).model_copy(update={"time_ms": 0})
        warm = await styled.analyze_move(move, fen, depth=8, multipv=3)
        await styled.new_game()
        after_new_game = (await styled.analyze_move(move, fen, depth=8, multipv=3)).model_copy(update={"time_ms": 0})
        await styled.analyze_move(move, fen, depth=8, multipv=3)
        await styled.set_option("Hash", 16)
        after_hash = (await styled.analyze_move(move, fen, depth=8, multipv=3)).model_copy(update={"time_ms": 0})
    assert warm.nodes < first.nodes
    assert after_new_game == first
    assert after_hash == first


async def test_analysis_sequence_is_deterministic(engine_path: Path) -> None:
    """With a warm TT a result depends on earlier commands, but the same command sequence gives the same results."""
    runs: list[list[AnalyzeMoveResult]] = []
    for _ in range(2):
        async with EngineClient(engine_path, hash_mb=16) as client:
            runs.append(
                [
                    (await client.analyze_move(move, fen, depth=8, multipv=2)).model_copy(update={"time_ms": 0})
                    for fen, move in ANALYSIS_SEQUENCE
                ]
            )
    assert runs[0] == runs[1]
