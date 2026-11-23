"""Milestone 6: bench signature, concurrent stress and long-running soak (leak check)."""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path

import psutil
import pytest

from regence_sdk import EngineClient, EngineCommandError, EngineError, load_profile
from regence_sdk.bot_selector import available_profiles
from regence_sdk.engine_client import NO_WINDOW_FLAGS

STARTPOS = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
MIDDLEGAME = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP1B1PPP/R2QKB1R w KQ - 0 8"
ENDGAME = "8/5pk1/6p1/8/3R4/6P1/5PK1/3r4 w - - 0 1"


# --------------------------------------------------------------------------- bench
async def test_bench_signature_is_deterministic(engine_path: Path) -> None:
    async with EngineClient(engine_path, hash_mb=16) as a:
        first = await a.bench(depth=6)
        second = await a.bench(depth=6)
    async with EngineClient(engine_path, hash_mb=64) as b:
        # Unrelated work with another personality and hash size must not change the signature.
        await b.apply_profile(load_profile("tal_attacker"))
        await b.go(MIDDLEGAME, depth=8)
        third = await b.bench(depth=6)
        assert (await b.set_personality({})).name == "tal_attacker"  # personality restored
    assert first.positions == 8
    assert len(first.per_position) == 8
    assert all(n > 0 for n in first.per_position)
    assert first.nodes == sum(first.per_position)
    assert first.nps > 0
    assert first.depth == 6
    assert second.per_position == first.per_position
    assert third.per_position == first.per_position


async def test_bench_deeper_searches_more_nodes(engine: EngineClient) -> None:
    shallow = await engine.bench(depth=4)
    deep = await engine.bench(depth=6)
    assert deep.nodes > shallow.nodes


@pytest.mark.parametrize("interrupt", ["stop", "quit"])
def test_interrupted_bench_reports_an_error_not_a_signature(engine_path: Path, interrupt: str) -> None:
    proc = subprocess.run(
        [str(engine_path)],
        input=f"bench depth 20\n{interrupt}\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        creationflags=NO_WINDOW_FLAGS,
    )
    lines = proc.stdout.splitlines()
    assert not any(line.startswith("bench ") for line in lines), lines
    assert any(line.startswith('error {"command":"bench"') and "interrupted" in line for line in lines), lines


@pytest.mark.parametrize("line", ["bench depth 0", "bench depth 21", "bench depth x", "bench depth", "bench nodes 5"])
async def test_bench_rejects_bad_arguments(engine: EngineClient, line: str) -> None:
    async with engine._lock:
        await engine._send(line)
        with pytest.raises(EngineCommandError) as exc:
            await engine._read_until(lambda ln: ln.startswith("bench "), 10.0)
    assert exc.value.command == "bench"
    await engine.is_ready()


# --------------------------------------------------------------------------- pipe integrity (ARCHITECTURE §7)
def _assert_process_gone(pid: int) -> None:
    try:
        psutil.Process(pid).wait(timeout=5)
    except psutil.NoSuchProcess:
        return


async def test_timeout_poisons_the_client_and_kills_the_engine(engine_path: Path) -> None:
    """After a timed-out read the engine's late answer must never be returned for a later request."""
    async with EngineClient(engine_path, hash_mb=8, command_timeout=0.3, book=False) as client:
        pid = client.pid
        assert pid is not None
        with pytest.raises(EngineError, match="did not answer"):
            await client.analyze_move("d1a4", MIDDLEGAME, depth=40)
        assert not client.running
        _assert_process_gone(pid)
        # Long enough for a surviving engine to print the stale answer; the client must refuse, not read it.
        await asyncio.sleep(0.5)
        for call in (
            client.analyze_move("e2e4", STARTPOS, depth=2),
            client.is_ready(),
            client.set_option("Hash", 1),
            client.eval_json(ENDGAME),
        ):
            with pytest.raises(EngineError, match="did not answer") as exc:
                await call
            assert not isinstance(exc.value, EngineCommandError)


async def test_cancelled_command_poisons_the_client(engine_path: Path) -> None:
    async with EngineClient(engine_path, hash_mb=8, command_timeout=60.0, book=False) as client:
        pid = client.pid
        assert pid is not None
        task = asyncio.create_task(client.go(MIDDLEGAME, depth=40))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client.running
        _assert_process_gone(pid)
        with pytest.raises(EngineError, match="cancelled"):
            await client.go(STARTPOS, depth=2)


async def test_error_line_does_not_poison_the_client(engine_path: Path) -> None:
    async with EngineClient(engine_path, hash_mb=8, book=False) as client:
        with pytest.raises(EngineCommandError):
            await client.analyze_move("e2e5", STARTPOS, depth=2)
        assert client.running
        result = await client.analyze_move("e2e4", STARTPOS, depth=2)
        assert result.move == "e2e4"


async def test_restart_gives_a_fresh_engine_for_the_next_request(engine_path: Path) -> None:
    async with EngineClient(engine_path, hash_mb=8, command_timeout=0.3, book=False) as client:
        old_pid = client.pid
        with pytest.raises(EngineError):
            await client.analyze_move("d1a4", MIDDLEGAME, depth=40)
        client.command_timeout = 60.0
        await client.restart()
        assert client.running
        assert client.pid not in (None, old_pid)
        assert client.name is not None
        result = await client.analyze_move("e2e4", STARTPOS, depth=3)
        assert result.move == "e2e4"
        assert result.fen == STARTPOS  # an answer to this request, not the stale MIDDLEGAME one
        # restart() on a healthy client just replaces the process.
        healthy_pid = client.pid
        await client.restart()
        assert client.pid != healthy_pid
        assert (await client.go(KIWIPETE, depth=3)).move != "0000"


# --------------------------------------------------------------------------- concurrent stress
async def _run_commands(client: EngineClient, index: int, steps: int, *, allow_infinite: bool) -> int:
    """Mixed commands on one client, each naming its own position; returns the number completed."""
    profiles = available_profiles()
    done = 0
    for step in range(steps):
        kind = (step + index) % 10
        if kind == 8 and not allow_infinite:
            kind = 0  # on a shared client, one task's `stop` would end another task's infinite search
        if kind == 0:
            best = await client.go(MIDDLEGAME, depth=5)
            assert best.move != "0000"
        elif kind == 1:
            best = await client.go(KIWIPETE, nodes=5000)
            assert best.move != "0000"
        elif kind == 2:
            analysis = await client.analyse(KIWIPETE, depth=4, multipv=3)
            assert len(analysis.candidates) == 3
        elif kind == 3:
            result = await client.analyze_move("e2e4", STARTPOS, depth=4, multipv=2)
            assert result.move == "e2e4"
        elif kind == 4:
            trace = await client.eval_json(ENDGAME)
            assert trace.total == sum(t.cp for t in trace.terms.values())
        elif kind == 5:
            perft = await client.perft(3, KIWIPETE)
            assert perft.nodes == 97_862
        elif kind == 6:
            assert await client.see("e2a6", KIWIPETE) >= 0
        elif kind == 7:
            echo = await client.apply_profile(load_profile(profiles[(step + index) % len(profiles)]))
            assert echo.name in profiles
        elif kind == 8:
            await client.go_infinite(MIDDLEGAME)
            await asyncio.sleep(0.02)
            assert (await client.stop()).move != "0000"
        else:
            await client.new_game()
            await client.is_ready()
        done += 1
    return done


async def _mixed_session(engine_path: Path, index: int) -> int:
    async with EngineClient(engine_path, hash_mb=8, command_timeout=60.0) as client:
        return await _run_commands(client, index, 50, allow_infinite=True)


@pytest.mark.slow
async def test_concurrent_clients_stress(engine_path: Path) -> None:
    clients = 8
    started = time.perf_counter()
    async with asyncio.timeout(240):
        completed = await asyncio.gather(*(_mixed_session(engine_path, i) for i in range(clients)))
    elapsed = time.perf_counter() - started
    assert completed == [50] * clients
    print(f"\n{clients} clients x 50 commands in {elapsed:.1f} s")


@pytest.mark.slow
async def test_concurrent_tasks_share_one_client(engine_path: Path) -> None:
    """8 tasks interleave 25 commands each on one client: the lock must keep every reply with its request."""
    async with EngineClient(engine_path, hash_mb=8, command_timeout=60.0) as client:
        async with asyncio.timeout(240):
            completed = await asyncio.gather(*(_run_commands(client, i, 25, allow_infinite=False) for i in range(8)))
        assert completed == [25] * 8
        await client.is_ready()


# --------------------------------------------------------------------------- soak (leak check)
SOAK_SEARCHES = 10_000
SAMPLE_EVERY = 500
WARMUP_SEARCHES = 2_000


@pytest.mark.slow
async def test_soak_rss_is_stable(engine_path: Path) -> None:
    async with EngineClient(engine_path, hash_mb=1, command_timeout=60.0) as client:
        assert client.pid is not None
        proc = psutil.Process(client.pid)
        samples: list[tuple[int, int]] = []
        searches = 0
        cycle = 0
        tal = load_profile("tal_attacker")
        while searches < SOAK_SEARCHES:
            phase = cycle % 8
            if phase == 0:
                await client.go(None, ["e2e4", "e7e5", "g1f3"], depth=3)
            elif phase == 1:
                await client.go(KIWIPETE, nodes=400)
            elif phase == 2:
                await client.analyse(MIDDLEGAME, depth=2, multipv=2)
            elif phase == 3:
                await client.analyze_move("d1a4", MIDDLEGAME, depth=2)
            elif phase == 4:
                await client.go(ENDGAME, depth=4)
            elif phase == 5:
                await client.apply_profile(tal)
                await client.go(MIDDLEGAME, nodes=300)
            elif phase == 6:
                await client.reset_profile()
                await client.eval_json(KIWIPETE)
                await client.see("e2a6", KIWIPETE)
                await client.go(KIWIPETE, depth=2)
            else:
                await client.go(None, ["d2d4", "d7d5", "c2c4", "e7e6"], nodes=500)
            searches += 1
            cycle += 1
            if searches % SAMPLE_EVERY == 0:
                samples.append((searches, proc.memory_info().rss))
        allocations = await client.allocations()

    baseline = max(rss for n, rss in samples if n <= WARMUP_SEARCHES)
    later = [(n, rss) for n, rss in samples if n > WARMUP_SEARCHES]
    worst = max(rss for _, rss in later)
    print(
        f"\nsoak: {searches} searches, RSS baseline {baseline / 2**20:.2f} MiB, worst later {worst / 2**20:.2f} MiB "
        f"({100 * (worst / baseline - 1):+.2f} %), engine allocations {allocations}"
    )
    assert len(later) >= 10
    for n, rss in later:
        assert rss <= 1.05 * baseline, (n, rss, baseline)
