"""Milestone 8: standard UCI options for GUIs (Ponder, Move Overhead, Threads, UCI_LimitStrength/UCI_Elo,
UCI_Chess960). ARCHITECTURE §6.1."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from regence_sdk.engine_client import NO_WINDOW_FLAGS

KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
# Chess960 perft reference (chessprogramming.org "Chess960 Perft Results", position 1), Shredder-FEN castling.
FRC1 = "bqnb1rkr/pp3ppp/3ppn2/2p5/5P2/P2P4/NPP1P1PP/BQ1BNRKR w HFhf - 2 9"
FRC1_PERFT = {1: 21, 2: 528, 3: 12_189, 4: 326_672}


class RawEngine:
    """Line-level access to the engine, for protocol timing that the SDK client deliberately hides."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.log: list[str] = []  # every line read so far

    async def send(self, line: str) -> None:
        assert self.proc.stdin is not None  # created with stdin=PIPE
        self.proc.stdin.write((line + "\n").encode())
        await self.proc.stdin.drain()

    async def readline(self, wait_s: float) -> str:
        assert self.proc.stdout is not None  # created with stdout=PIPE
        raw = await asyncio.wait_for(self.proc.stdout.readline(), wait_s)
        if not raw:
            raise EOFError("engine closed its output")
        line = raw.decode().rstrip("\r\n")
        self.log.append(line)
        return line

    async def expect(self, prefix: str | tuple[str, ...], wait_s: float = 10.0) -> tuple[str, list[str]]:
        """Reads until a line starting with `prefix`; returns it and every line before it."""
        seen: list[str] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        while True:
            line = await self.readline(max(0.01, deadline - loop.time()))
            if line.startswith(prefix):
                return line, seen
            seen.append(line)

    async def silent_for(self, prefix: str, seconds: float) -> bool:
        """True if no line starting with `prefix` arrives within `seconds`."""
        try:
            await self.expect(prefix, seconds)
        except TimeoutError:
            return True
        return False

    async def sync(self) -> list[str]:
        await self.send("isready")
        return (await self.expect("readyok"))[1]

    async def uci(self) -> list[str]:
        await self.send("uci")
        return (await self.expect("uciok"))[1]


@pytest.fixture
async def raw(engine_path: Path) -> AsyncIterator[RawEngine]:
    proc = await asyncio.create_subprocess_exec(
        str(engine_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=NO_WINDOW_FLAGS,
    )
    engine = RawEngine(proc)
    await engine.uci()
    try:
        yield engine
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def _options(lines: list[str]) -> dict[str, str]:
    """option name -> the rest of its declaration."""
    out: dict[str, str] = {}
    for ln in lines:
        if ln.startswith("option name "):
            name, _, rest = ln[len("option name ") :].partition(" type ")
            out[name] = "type " + rest
    return out


async def _personality(raw: RawEngine) -> dict[str, object]:
    await raw.send("set_personality json {}")
    line, _ = await raw.expect("personality ")
    result: dict[str, object] = json.loads(line[len("personality ") :])
    return result


# --------------------------------------------------------------------------- declarations


async def test_standard_options_are_declared(raw: RawEngine) -> None:
    opts = _options(await raw.uci())
    assert opts["Ponder"] == "type check default false"
    assert opts["Move Overhead"] == "type spin default 10 min 0 max 5000"
    assert opts["Threads"] == "type spin default 1 min 1 max 64"
    assert opts["UCI_LimitStrength"] == "type check default false"
    assert opts["UCI_Elo"] == "type spin default 3200 min 400 max 3200"
    assert opts["UCI_Chess960"] == "type check default false"


@pytest.mark.parametrize(
    "command",
    [
        "setoption name Ponder value true",
        "setoption name Ponder value false",
        "setoption name Move Overhead value 100",
        "setoption name Threads value 1",
        "setoption name Threads value 4",
        "setoption name UCI_LimitStrength value false",
        "setoption name UCI_Elo value 1500",
        "setoption name UCI_Chess960 value false",
    ],
)
async def test_standard_options_are_accepted(raw: RawEngine, command: str) -> None:
    await raw.send(command)
    assert not any(ln.startswith("error ") for ln in await raw.sync())


@pytest.mark.parametrize(
    "command",
    [
        "setoption name Ponder value maybe",
        "setoption name UCI_Chess960 value 1",
        "setoption name UCI_LimitStrength value yes",
        "setoption name Move Overhead value fast",
    ],
)
async def test_invalid_standard_option_values_are_errors(raw: RawEngine, command: str) -> None:
    await raw.send(command)
    assert any(ln.startswith('error {"command":"setoption"') for ln in await raw.sync())


async def test_threads_out_of_range_is_clamped_silently(raw: RawEngine) -> None:
    await raw.send("setoption name Threads value 1000")
    await raw.send("position startpos")
    await raw.send("go depth 6")
    best, lines = await raw.expect("bestmove ")
    assert best != "bestmove 0000"
    assert not any(ln.startswith(("error ", "info string Threads")) for ln in lines)


# --------------------------------------------------------------------------- pondering


@pytest.mark.timing
async def test_ponder_holds_bestmove_until_ponderhit(raw: RawEngine) -> None:
    await raw.send("position startpos moves e2e4")
    await raw.send("go ponder wtime 2000 btime 2000")
    # The clock budget would be spent long before 1.5 s; while pondering the clock does not run.
    assert await raw.silent_for("bestmove", 1.5)
    t0 = time.monotonic()
    await raw.send("ponderhit")
    line, _ = await raw.expect("bestmove", 3.0)
    assert time.monotonic() - t0 < 1.5
    assert len(line.split()) >= 2
    # The search kept deepening while pondering instead of stopping at the clock budget (~0.2 s).
    times = [int(ln.split()[ln.split().index("time") + 1]) for ln in raw.log if ln.startswith("info depth")]
    assert max(times) > 500


@pytest.mark.timing
async def test_ponderhit_after_the_search_finished_answers_at_once(raw: RawEngine) -> None:
    await raw.send("position startpos")
    await raw.send("go ponder depth 3")
    assert await raw.silent_for("bestmove", 0.5)
    t0 = time.monotonic()
    await raw.send("ponderhit")
    await raw.expect("bestmove", 2.0)
    assert time.monotonic() - t0 < 0.5


@pytest.mark.timing
async def test_stop_during_ponder_answers_promptly(raw: RawEngine) -> None:
    await raw.send("position startpos")
    await raw.send("go ponder wtime 60000 btime 60000")
    assert await raw.silent_for("bestmove", 0.3)
    t0 = time.monotonic()
    await raw.send("stop")
    await raw.expect("bestmove", 2.0)
    assert time.monotonic() - t0 < 0.5


@pytest.mark.timing
async def test_ponderhit_uses_the_clock_from_ponderhit(raw: RawEngine) -> None:
    # 6 s for 2 moves: a hard limit of about 2 s and a soft limit of about 1.2 s. After 3 s of pondering,
    # a clock counted from `go` would already be past the hard limit and answer at once; counted from
    # ponderhit, the engine still thinks for at least the soft limit.
    await raw.send("position startpos")
    await raw.send("go ponder wtime 6000 btime 6000 movestogo 2")
    await asyncio.sleep(3.0)
    await raw.send("ponderhit")
    t0 = time.monotonic()
    await raw.expect("bestmove", 15.0)
    assert 0.5 < time.monotonic() - t0 < 3.0


async def test_ponderhit_when_idle_is_ignored(raw: RawEngine) -> None:
    await raw.send("ponderhit")
    lines = await raw.sync()
    assert any(ln.startswith("info string ponderhit") for ln in lines)
    assert not any(ln.startswith(("bestmove", "error ")) for ln in lines)


async def test_eof_during_ponder_ends_the_engine(raw: RawEngine) -> None:
    await raw.send("position startpos")
    await raw.send("go ponder wtime 60000 btime 60000")
    await asyncio.sleep(0.2)
    assert raw.proc.stdin is not None
    raw.proc.stdin.close()
    await raw.expect("bestmove", 5.0)
    assert await asyncio.wait_for(raw.proc.wait(), 5.0) == 0


# --------------------------------------------------------------------------- Move Overhead


async def _search_nodes(raw: RawEngine, go: str) -> tuple[int, int]:
    """(nodes, engine-reported ms) of a search, from its last info line."""
    await raw.send("ucinewgame")
    await raw.send("position startpos")
    await raw.send(go)
    _, before = await raw.expect("bestmove", 20.0)
    info = [ln.split() for ln in before if ln.startswith("info depth")][-1]
    return int(info[info.index("nodes") + 1]), int(info[info.index("time") + 1])


@pytest.mark.timing
async def test_move_overhead_shrinks_the_clock_budget(raw: RawEngine) -> None:
    await raw.send("setoption name Move Overhead value 0")
    free_nodes, _ = await _search_nodes(raw, "go wtime 3000 btime 3000")
    await raw.send("setoption name Move Overhead value 2900")
    tight_nodes, tight_ms = await _search_nodes(raw, "go wtime 3000 btime 3000")
    assert tight_nodes < free_nodes
    assert tight_ms < 60


@pytest.mark.timing
async def test_move_overhead_applies_to_movetime(raw: RawEngine) -> None:
    await raw.send("setoption name Move Overhead value 300")
    await raw.send("position startpos")
    t0 = time.monotonic()
    await raw.send("go movetime 600")
    await raw.expect("bestmove", 5.0)
    assert time.monotonic() - t0 < 0.5


# --------------------------------------------------------------------------- UCI_LimitStrength / UCI_Elo


async def test_limit_strength_maps_to_the_bot_model(raw: RawEngine) -> None:
    await raw.send("setoption name UCI_Elo value 1500")
    await raw.send("setoption name UCI_LimitStrength value true")
    bot = (await _personality(raw))["bot"]
    assert isinstance(bot, dict)
    assert bot["enabled"] is True
    assert bot["target_elo"] == 1500


async def test_limit_strength_shares_state_with_botmode(raw: RawEngine) -> None:
    await raw.send("setoption name UCI_LimitStrength value true")
    await raw.send("setoption name BotMode value false")
    bot = (await _personality(raw))["bot"]
    assert isinstance(bot, dict)
    assert bot["enabled"] is False
    await raw.send("setoption name TargetElo value 1800")
    bot = (await _personality(raw))["bot"]
    assert isinstance(bot, dict)
    assert bot["target_elo"] == 1800


async def test_limited_strength_plays_sampled_moves(raw: RawEngine) -> None:
    await raw.send("setoption name UCI_Elo value 800")
    await raw.send("setoption name UCI_LimitStrength value true")
    await raw.send("position startpos moves e2e4 e7e5 g1f3")
    await raw.send("go depth 6")
    _, before = await raw.expect("bestmove", 20.0)
    assert any(ln.startswith("info string bot personality") for ln in before)


# --------------------------------------------------------------------------- Chess960


async def _perft(raw: RawEngine, depth: int) -> dict[str, object]:
    await raw.send(f"divide {depth}")
    line, _ = await raw.expect("divide ", 60.0)
    result: dict[str, object] = json.loads(line[len("divide ") :])
    return result


@pytest.mark.parametrize(("depth", "expected"), sorted(FRC1_PERFT.items()))
async def test_chess960_perft_reference(raw: RawEngine, depth: int, expected: int) -> None:
    await raw.send("setoption name UCI_Chess960 value true")
    await raw.send(f"position fen {FRC1}")
    assert (await _perft(raw, depth))["nodes"] == expected


async def test_chess960_castling_is_king_takes_rook(raw: RawEngine) -> None:
    await raw.send("setoption name UCI_Chess960 value true")
    await raw.send(f"position fen {KIWIPETE}")
    moves = (await _perft(raw, 1))["moves"]
    assert isinstance(moves, dict)
    assert {"e1h1", "e1a1"} <= set(moves)
    assert not {"e1g1", "e1c1"} & set(moves)


async def test_standard_castling_notation_without_chess960(raw: RawEngine) -> None:
    await raw.send(f"position fen {KIWIPETE}")
    moves = (await _perft(raw, 1))["moves"]
    assert isinstance(moves, dict)
    assert {"e1g1", "e1c1"} <= set(moves)
    assert not {"e1h1", "e1a1"} & set(moves)


async def test_chess960_castling_move_in_and_out(raw: RawEngine) -> None:
    await raw.send("setoption name UCI_Chess960 value true")
    await raw.send(f"position fen {KIWIPETE}")
    await raw.send("go depth 2 searchmoves e1h1")
    line, _ = await raw.expect("bestmove", 10.0)
    assert line.split()[1] == "e1h1"
    await raw.send(f"position fen {KIWIPETE} moves e1h1")
    await raw.send("d")
    fen, _ = await raw.expect("fen ")
    assert fen.split()[1] == "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R4RK1"


async def test_chess960_shredder_fen_needs_the_option(raw: RawEngine) -> None:
    await raw.send(f"position fen {FRC1}")
    lines = await raw.sync()
    assert any(ln.startswith('error {"command":"position"') for ln in lines)


# --------------------------------------------------------------------------- go argument parsing (found by fuzzing)


async def test_unknown_go_token_does_not_swallow_the_next_one(raw: RawEngine) -> None:
    # `foo` once consumed `depth` as its value, so the search ran without a limit.
    await raw.send("position startpos")
    await raw.send("go foo depth 2")
    _, before = await raw.expect("bestmove", 5.0)
    depths = [int(ln.split()[2]) for ln in before if ln.startswith("info depth")]
    assert depths
    assert max(depths) == 2


@pytest.mark.parametrize(
    "go",
    ["go depth", "go depth x", "go movetime abc depth 2", "go wtime 1000 btime", "go nodes -", "go mate"],
)
async def test_bad_go_value_is_an_error_not_an_infinite_search(raw: RawEngine, go: str) -> None:
    await raw.send("position startpos")
    await raw.send(go)
    line, _ = await raw.expect(("error ", "bestmove"), 5.0)
    assert line.startswith('error {"command":"go"')
    assert not any(ln.startswith("bestmove") for ln in await raw.sync())


@pytest.mark.parametrize("move", ["weighted", "z9z9", "e2e9", "i2i4", "e2e4k", "e7e8Q", "e2", "e2e4e5"])
async def test_malformed_move_text_is_rejected(raw: RawEngine, move: str) -> None:
    # chess-library's square parser maps letters outside a-h to out-of-range squares; the move text is
    # checked first (an out-of-bounds read found by fuzzing `position startpos moves weighted`).
    for command in (f"position startpos moves {move}", f"see {move}", f"analyze_move move {move} depth 1"):
        await raw.send("position startpos")
        await raw.send(command)
        lines = await raw.sync()
        assert any(ln.startswith("error ") for ln in lines), command


@pytest.mark.parametrize(
    ("chess960", "fen"),
    [
        (True, "bqnb1rkr/pp3ppp/3ppn2/2p5/5P2/P2P4/NPP1P1PP/BQ1BNRKR w HFhf\x86 - 2 9"),  # stray byte (fuzzing)
        (True, "bqnb1rkr/pp3ppp/3ppn2/2p5/5P2/P2P4/NPP1P1PP/BQ1BNRKR w HAha - 2 9"),  # no rook on a1/a8
        (True, "bqnb1rkr/pp3ppp/3ppn2/2p5/5P2/P2P4/NPP1P1PP/BQ1BNRKR w Zz - 2 9"),
        (False, "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQ1KNR w KQkq - 0 1"),  # standard chess, king on f1
        (False, "r3k2r/8/8/8/8/8/8/R4K1R w KQkq - 0 1"),  # once produced "f1g1" twice (castling and step)
    ],
)
async def test_castling_rights_need_king_and_rook_in_place(raw: RawEngine, chess960: bool, fen: str) -> None:
    await raw.send(f"setoption name UCI_Chess960 value {'true' if chess960 else 'false'}")
    await raw.send(f"position fen {fen}")
    assert any(ln.startswith('error {"command":"position"') for ln in await raw.sync())
    await raw.send("d")
    line, _ = await raw.expect("fen ")
    assert line.split()[1] == "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"  # board left unchanged


async def test_standard_fen_without_the_rook_drops_that_right(raw: RawEngine) -> None:
    # chess-library removes a K/Q right whose rook is missing; the position stays usable.
    await raw.send("position fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBN1 w KQkq - 0 1")
    await raw.send("d")
    line, before = await raw.expect("fen ")
    assert not any(ln.startswith("error ") for ln in before)
    assert line.split()[3] == "Qkq"


@pytest.mark.parametrize(
    "fen",
    [
        "8/Pp7/8/8/8/8/8/k6K w - - 0 1",  # a rank of 9 squares (was shifted silently; found by fuzzing)
        "8/8/8/8/8/8/8/8/k6K w - - 0 1",  # 9 ranks
        "8/8/8/8/8/8/k6K w - - 0 1",  # 7 ranks
        "8/8/8/8/8/8/8/k5K w - - 0 1",  # a rank of 7 squares
        "8/Pp6/8/8/8/8/K7/1k6 w - - 0 1",  # kings touching: search crashed on it
        "4k3/8/8/8/8/8/8/4R1K1 w - - 0 1",  # the side that just moved is in check
        "P3k3/8/8/8/8/8/8/4K3 w - - 0 1",  # pawn on the last rank
        "4k3/8/8/8/8/8/8/p3K3 b - - 0 1",  # pawn on the first rank
        "4k3/8/8/8/8/8/8/4KX2 w - - 0 1",  # unknown piece letter
        "4k3/8/8/8/8/8/8/8 w - - 0 1",  # no white king (chess-library's setFen needs both kings)
        "4k3/8/8/8/8/8/8/3KK3 w - - 0 1",  # two white kings
    ],
)
async def test_impossible_positions_are_rejected(raw: RawEngine, fen: str) -> None:
    await raw.send(f"position fen {fen}")
    assert any(ln.startswith('error {"command":"position"') for ln in await raw.sync())
    await raw.send("go depth 2")
    line, _ = await raw.expect("bestmove", 10.0)  # still searching the start position, alive
    assert line.split()[1] in {"e2e4", "d2d4", "g1f3", "b1c3", "c2c4", "e2e3", "d2d3", "g2g3", "b2b3", "c2c3"}


async def test_side_to_move_in_check_is_a_legal_position(raw: RawEngine) -> None:
    await raw.send("position fen 4k3/8/8/8/8/8/8/4R1K1 b - - 0 1")
    assert not any(ln.startswith("error ") for ln in await raw.sync())


@pytest.mark.parametrize(
    "args", ["set", "set 0", "set 0 1", "set x 1 1", "set 0 1 y", "set 0 1 2 3", "bogus", "reset now"]
)
async def test_malformed_eval_params_commands_are_errors(raw: RawEngine, args: str) -> None:
    await raw.send("eval_params")
    before, _ = await raw.expect("eval_params ")
    await raw.send(f"eval_params {args}")
    assert any(ln.startswith('error {"command":"eval_params"') for ln in await raw.sync())
    await raw.send("eval_params")
    after, _ = await raw.expect("eval_params ")
    assert after == before


@pytest.mark.parametrize(
    "fen",
    [
        "4k3/8/8/3PP3/8/8/8/4K3 w - d6 0 2",  # d5 holds a white pawn: e5xd6 would remove it (fuzzing find)
        "4k3/8/8/4P3/8/8/8/4K3 w - d6 0 2",  # nothing on d5 to take
        "4k3/8/3p4/3pP3/8/8/8/4K3 w - d6 0 2",  # d6 occupied
        "4k3/3p4/8/3pP3/8/8/8/4K3 w - d6 0 2",  # d7 occupied: the pawn could not have come from there
        "4k3/8/8/8/3p4/8/8/4K3 b - e3 0 2",  # Black to move: e3 needs a white pawn on e4, there is none
    ],
)
async def test_inconsistent_en_passant_square_is_rejected(raw: RawEngine, fen: str) -> None:
    await raw.send("position startpos moves e2e4")
    for command in (f"position fen {fen}", f"replay fen {fen} moves Kd1"):
        await raw.send(command)
        assert any(ln.startswith("error ") and "en passant" in ln for ln in await raw.sync()), command
    await raw.send("d")
    line, _ = await raw.expect("fen ")
    assert line == "fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


async def test_consistent_en_passant_square_is_kept(raw: RawEngine) -> None:
    await raw.send("position fen 4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2 moves e5d6")
    assert not any(ln.startswith("error ") for ln in await raw.sync())
    await raw.send("d")
    line, _ = await raw.expect("fen ")
    assert line.startswith("fen 4k3/8/3P4/8/8/8/8/4K3 b")
