"""Milestone 1: chess-library move generation (perft) and the UCI base loop."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

import regence_sdk
from regence_sdk import EngineClient, EngineCommandError, EngineError
from regence_sdk.engine_client import NO_WINDOW_FLAGS

STARTPOS = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
POS3 = "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1"
POS4 = "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1"
POS5 = "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8"
POS6 = "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10"

# Reference node counts from the standard perft suite (chessprogramming.org "Perft Results").
PERFT_CASES: list[tuple[str, str, int, int]] = [
    ("startpos", STARTPOS, 1, 20),
    ("startpos", STARTPOS, 2, 400),
    ("startpos", STARTPOS, 3, 8_902),
    ("startpos", STARTPOS, 4, 197_281),
    ("startpos", STARTPOS, 5, 4_865_609),
    ("kiwipete", KIWIPETE, 1, 48),
    ("kiwipete", KIWIPETE, 2, 2_039),
    ("kiwipete", KIWIPETE, 3, 97_862),
    ("kiwipete", KIWIPETE, 4, 4_085_603),
    ("pos3-ep", POS3, 1, 14),
    ("pos3-ep", POS3, 2, 191),
    ("pos3-ep", POS3, 3, 2_812),
    ("pos3-ep", POS3, 4, 43_238),
    ("pos3-ep", POS3, 5, 674_624),
    ("pos4-promo", POS4, 1, 6),
    ("pos4-promo", POS4, 2, 264),
    ("pos4-promo", POS4, 3, 9_467),
    ("pos4-promo", POS4, 4, 422_333),
    ("pos5", POS5, 1, 44),
    ("pos5", POS5, 2, 1_486),
    ("pos5", POS5, 3, 62_379),
    ("pos5", POS5, 4, 2_103_487),
    ("pos6", POS6, 1, 46),
    ("pos6", POS6, 2, 2_079),
    ("pos6", POS6, 3, 89_890),
    ("pos6", POS6, 4, 3_894_594),
]

_POPEN_FLAGS = NO_WINDOW_FLAGS


def _run_raw(engine_path: Path, script: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(engine_path)],
        input=script,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=_POPEN_FLAGS,
    )


# --------------------------------------------------------------------------- perft
@pytest.mark.parametrize(
    ("name", "fen", "depth", "expected"),
    PERFT_CASES,
    ids=[f"{n}-d{d}" for n, _, d, _ in PERFT_CASES],
)
async def test_perft_reference_counts(engine: EngineClient, name: str, fen: str, depth: int, expected: int) -> None:
    result = await engine.perft(depth, fen)
    assert result.depth == depth
    assert result.nodes == expected, f"{name} perft({depth})"


@pytest.mark.timing
async def test_perft5_startpos_under_100ms(engine: EngineClient) -> None:
    """Milestone 1 DoD: perft(5) == 4,865,609 in < 100 ms (engine-reported)."""
    result = await engine.perft(5)
    assert result.nodes == 4_865_609
    assert result.time_ms < 100, f"perft(5) took {result.time_ms} ms"


async def test_perft_depth_zero_is_one(engine: EngineClient) -> None:
    assert (await engine.perft(0)).nodes == 1


async def test_divide_sums_to_perft_and_lists_every_root_move(engine: EngineClient) -> None:
    divided = await engine.perft(3, KIWIPETE, divide=True)
    assert divided.moves is not None
    assert len(divided.moves) == 48
    assert sum(divided.moves.values()) == divided.nodes == 97_862
    assert divided.moves["e1g1"] > 0  # castling encoded as UCI king move
    assert all(len(m) in (4, 5) for m in divided.moves)


async def test_divide_promotions_are_distinct_moves(engine: EngineClient) -> None:
    divided = await engine.perft(1, POS5, divide=True)
    assert divided.moves is not None
    # d7xc8 capture-promotions: one move per promotion piece
    assert {"d7c8q", "d7c8r", "d7c8b", "d7c8n"} <= set(divided.moves)


def test_go_perft_alias(engine_path: Path) -> None:
    proc = _run_raw(engine_path, "position startpos\ngo perft 3\n")
    line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("divide "))
    payload = json.loads(line[len("divide ") :])
    assert payload["nodes"] == 8_902
    assert len(payload["moves"]) == 20


async def test_perft_rejects_bad_depth(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="perft"):
        await engine.perft(-1)
    assert (await engine.perft(1)).nodes == 20  # pipe still in sync


# --------------------------------------------------------------------------- handshake & options
def test_uci_handshake_raw(engine_path: Path) -> None:
    proc = _run_raw(engine_path, "uci\nquit\n")
    lines = proc.stdout.splitlines()
    assert proc.returncode == 0
    assert lines[0] == f"id name Regence {regence_sdk.__version__}"
    assert lines[1].startswith("id author ")
    assert lines[-1] == "uciok"
    options = [ln for ln in lines if ln.startswith("option name ")]
    assert any(ln.startswith("option name Hash type spin") for ln in options)
    assert any(ln.startswith("option name MultiPV type spin") for ln in options)
    assert all(" type " in ln for ln in options)


async def test_client_parses_options(engine: EngineClient) -> None:
    for name in ("Hash", "MultiPV", "Clear Hash", "Contempt", "BotMode"):
        assert name in engine.options
    assert engine.options["Hash"] == "16"
    assert engine.options["MultiPV"] == "1"


async def test_setoption_unknown_and_invalid_raise(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="unknown option"):
        await engine.set_option("NoSuchOption", 3)
    with pytest.raises(EngineCommandError, match="invalid value"):
        await engine.set_option("Hash", "lots")
    await engine.set_option("Hash", 8)
    await engine.set_option("Clear Hash", "")
    await engine.is_ready()


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ("150", True),
        ("+150", True),
        ("-20", True),
        ("0", True),
        ("9223372036854775807", True),  # clamped to the option range
        ("", False),
        ("+", False),
        ("-", False),
        ("++5", False),
        ("+-5", False),
        ("12x", False),
        ("1.5", False),
        ("0x10", False),
        ("99999999999999999999", False),  # beyond 64 bits
    ],
)
async def test_integer_option_values(engine: EngineClient, value: str, accepted: bool) -> None:
    """Integer parsing of protocol values (an optional '+' is accepted, anything else must be all digits)."""
    if accepted:
        await engine.set_option("Contempt", value)
    else:
        with pytest.raises(EngineCommandError, match="invalid value"):
            await engine.set_option("Contempt", value)
    await engine.is_ready()


async def test_ucinewgame_resets_to_startpos(engine: EngineClient) -> None:
    await engine.set_position(KIWIPETE)
    await engine.new_game()
    assert await engine.current_fen() == STARTPOS


def test_unknown_command_reports_info_string(engine_path: Path) -> None:
    proc = _run_raw(engine_path, "frobnicate\nisready\n")
    assert proc.stdout.splitlines() == ["info string unknown command: frobnicate", "readyok"]


def test_blank_lines_and_crlf_are_tolerated(engine_path: Path) -> None:
    proc = _run_raw(engine_path, "\r\n   \nisready\r\n")
    assert proc.stdout.splitlines() == ["readyok"]


# --------------------------------------------------------------------------- position
async def test_position_startpos_with_moves(engine: EngineClient) -> None:
    await engine.set_position(None, ["e2e4", "e7e5", "g1f3"])
    assert await engine.current_fen() == "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"


async def test_position_fen_with_castling_and_en_passant(engine: EngineClient) -> None:
    fen = "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3"
    await engine.set_position(fen, ["e5f6"])  # en passant capture
    assert await engine.current_fen() == "rnbqkbnr/ppp1p1pp/5P2/3p4/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 3"
    await engine.set_position(KIWIPETE, ["e1c1"])  # queenside castling
    assert (await engine.current_fen()).startswith("r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/2KR3R b kq")


async def test_position_promotion_move(engine: EngineClient) -> None:
    await engine.set_position(POS5, ["d7c8n"])  # under-promotion with capture
    fen = await engine.current_fen()
    assert fen.split()[0].startswith("rnNq1k1r/pp2bppp/")


async def test_illegal_move_is_rejected_and_board_unchanged(engine: EngineClient) -> None:
    await engine.set_position(None, ["e2e4"])
    with pytest.raises(EngineCommandError, match="illegal move: e7e4"):
        await engine.set_position(None, ["e2e4", "e7e4"])
    # The failed command must not clobber the previous position.
    assert await engine.current_fen() == "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


@pytest.mark.parametrize(
    "fen",
    [
        "not a fen",
        "8/8/8/8/8/8/8/8 w - - 0 1",  # no kings
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR x KQkq - 0 1",  # bad side to move
    ],
)
async def test_invalid_fen_is_rejected(engine: EngineClient, fen: str) -> None:
    with pytest.raises(EngineCommandError, match="invalid FEN"):
        await engine.set_position(fen)
    assert (await engine.perft(1)).nodes == 20  # still on startpos, pipe in sync


# --------------------------------------------------------------------------- go
async def test_go_depth_returns_legal_move_with_increasing_info(engine: EngineClient) -> None:
    divided = await engine.perft(1, divide=True)
    assert divided.moves is not None
    best = await engine.go(depth=6)
    assert best.move in divided.moves
    depths = [i.depth for i in best.info if i.multipv == 1]
    assert depths == list(range(1, 7))
    last = best.info[-1]
    assert last.pv[0] == best.move
    assert last.score_cp is not None
    assert last.nodes is not None
    assert last.nodes > 0
    if best.ponder is not None:
        assert last.pv[1] == best.ponder


async def test_go_nodes_limit(engine: EngineClient) -> None:
    best = await engine.go(nodes=20_000)
    assert best.info
    final_nodes = best.info[-1].nodes
    assert final_nodes is not None
    # Stops at the first check after the limit (checked every 1024 nodes).
    assert final_nodes < 20_000 + 50_000


@pytest.mark.timing
async def test_go_movetime_is_honoured(engine: EngineClient) -> None:
    await engine.go(depth=1)  # warm-up
    start = time.perf_counter()
    await engine.go(KIWIPETE, movetime=500)
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert 350 <= elapsed_ms <= 650, f"movetime 500 took {elapsed_ms:.0f} ms"


@pytest.mark.timing
async def test_go_clock_uses_fraction_of_remaining_time(engine: EngineClient) -> None:
    start = time.perf_counter()
    best = await engine.go(KIWIPETE, wtime=3000, btime=3000, winc=0, binc=0)
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert best.move
    assert elapsed_ms < 1200, f"used {elapsed_ms:.0f} ms of a 3 s clock"


@pytest.mark.timing
async def test_go_clock_with_a_single_legal_move_answers_at_once(engine: EngineClient) -> None:
    # The rook on g1 gives check and Kxg1 is the only legal move; pawns stay on the board afterwards.
    fen = "4k3/pp6/8/8/8/1P6/P6P/6rK w - - 0 1"
    start = time.perf_counter()
    best = await engine.go(fen, wtime=60000, btime=60000, winc=0, binc=0)
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert best.move == "h1g1"
    assert elapsed_ms < 150, f"used {elapsed_ms:.0f} ms for a forced move"


async def test_go_searchmoves_restricts_root(engine: EngineClient) -> None:
    best = await engine.go(depth=4, searchmoves=["a2a3", "h2h3"])
    assert best.move in {"a2a3", "h2h3"}
    assert all(i.pv[0] in {"a2a3", "h2h3"} for i in best.info)


async def test_go_without_limit_is_rejected_by_client(engine: EngineClient) -> None:
    with pytest.raises(ValueError, match="needs a limit"):
        await engine.go()


async def test_go_on_mated_position_returns_null_move(engine: EngineClient) -> None:
    # Fool's mate: white is checkmated.
    best = await engine.go("rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3", depth=3)
    assert best.move == "0000"


@pytest.mark.timing
async def test_go_infinite_then_stop(engine: EngineClient) -> None:
    await engine.go_infinite(KIWIPETE)
    await asyncio.sleep(0.3)
    start = time.perf_counter()
    best = await engine.stop()
    assert (time.perf_counter() - start) < 0.5
    assert best.move != "0000"
    assert best.info
    assert best.info[-1].depth >= 3
    await engine.is_ready()  # lock released, engine usable


async def test_stop_without_search_raises_in_client(engine: EngineClient) -> None:
    with pytest.raises(EngineError, match="no infinite search"):
        await engine.stop()


@pytest.mark.parametrize(
    "position",
    [
        "position startpos",
        # Bare kings: the search reaches MAX_DEPTH almost instantly, so this
        # exercises the "hold bestmove until stop" path of infinite mode.
        "position fen 8/8/8/4k3/8/8/8/4K3 w - - 0 1",
    ],
    ids=["startpos", "bare-kings-depth-cap"],
)
async def test_isready_answers_during_search_and_bestmove_waits_for_stop(engine_path: Path, position: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        str(engine_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=_POPEN_FLAGS,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    stdout = proc.stdout

    async def read_until(prefix: str) -> list[str]:
        out: list[str] = []
        while True:
            raw = await asyncio.wait_for(stdout.readline(), timeout=10)
            assert raw, "engine closed stdout"
            line = raw.decode().rstrip("\r\n")
            out.append(line)
            if line.startswith(prefix):
                return out

    try:
        proc.stdin.write(f"{position}\ngo infinite\n".encode())
        await proc.stdin.drain()
        await asyncio.sleep(0.2)
        proc.stdin.write(b"isready\n")
        await proc.stdin.drain()
        before_ready = await read_until("readyok")
        assert not any(ln.startswith("bestmove") for ln in before_ready), "infinite search ended before stop"
        await asyncio.sleep(0.2)
        proc.stdin.write(b"stop\n")
        await proc.stdin.drain()
        lines = await read_until("bestmove")
        assert lines[-1].split()[1] != "0000"
    finally:
        proc.stdin.write(b"quit\n")
        await proc.stdin.drain()
        assert await asyncio.wait_for(proc.wait(), timeout=5) == 0


# --------------------------------------------------------------------------- lifecycle
def test_eof_lets_finite_search_finish(engine_path: Path) -> None:
    proc = _run_raw(engine_path, "position startpos\ngo depth 7\n")
    assert proc.returncode == 0
    lines = proc.stdout.splitlines()
    assert lines[-1].startswith("bestmove ")
    assert any(ln.startswith("info depth 7 ") for ln in lines)


def test_quit_during_infinite_search_exits_promptly(engine_path: Path) -> None:
    proc = subprocess.Popen(
        [str(engine_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        creationflags=_POPEN_FLAGS,
    )
    assert proc.stdin is not None
    proc.stdin.write("position startpos\ngo infinite\n")
    proc.stdin.flush()
    time.sleep(0.3)
    start = time.perf_counter()
    proc.stdin.write("quit\n")
    proc.stdin.flush()
    assert proc.wait(timeout=5) == 0
    assert time.perf_counter() - start < 1.0


def test_eof_aborts_infinite_search(engine_path: Path) -> None:
    proc = _run_raw(engine_path, "position startpos\ngo infinite\n", timeout=10)
    assert proc.returncode == 0
    assert proc.stdout.splitlines()[-1].startswith("bestmove ")


async def test_every_line_is_flushed_immediately(engine_path: Path) -> None:
    """Windows pipe safety: a reply must be readable without closing stdin."""
    proc = await asyncio.create_subprocess_exec(
        str(engine_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=_POPEN_FLAGS,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    try:
        for _ in range(20):
            proc.stdin.write(b"isready\n")
            await proc.stdin.drain()
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=2)
            assert line.rstrip(b"\r\n") == b"readyok"
    finally:
        proc.stdin.write(b"quit\n")
        await proc.stdin.drain()
        await asyncio.wait_for(proc.wait(), timeout=5)


async def test_client_context_manager_shuts_down_cleanly(engine_path: Path) -> None:
    async with EngineClient(engine_path) as client:
        assert client.running
        proc = client._proc
        assert proc is not None
    assert proc.returncode == 0
    with pytest.raises(EngineError, match="not running"):
        await client.is_ready()
