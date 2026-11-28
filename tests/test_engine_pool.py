"""EnginePool (ARCHITECTURE §7): N engine processes, health check, restart of a poisoned or hung engine, bounded
waiting with backpressure."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import psutil
import pytest

from regence_sdk import EngineClient, EngineError, EnginePool, EnginePoolFull


async def test_jobs_run_in_parallel_on_different_engines(engine_path: Path) -> None:
    async with EnginePool(3, path=engine_path, book=False, hash_mb=8) as pool:
        busy: set[int] = set()
        peak = 0

        async def job(client: EngineClient) -> int:
            nonlocal peak
            assert client.pid is not None
            busy.add(client.pid)
            peak = max(peak, len(busy))
            await asyncio.sleep(0.2)  # hold the engine so the other jobs need the others
            nodes = (await client.perft(3)).nodes
            busy.discard(client.pid)
            return nodes

        results = await asyncio.gather(*(pool.run(job) for _ in range(6)))
    assert results == [8902] * 6
    assert peak == 3
    assert pool.size == 3


async def test_a_hung_engine_costs_one_request_and_is_restarted(engine_path: Path) -> None:
    async with EnginePool(1, path=engine_path, book=False, hash_mb=8, command_timeout=0.5) as pool:
        with pytest.raises(EngineError, match="did not answer"):
            await pool.run(lambda c: c.analyze_move("e2e4", depth=60))  # far beyond 0.5 s: the client is poisoned
        assert pool.restarts == 0  # restarted lazily, when the client is lent again
        assert (await pool.run(lambda c: c.perft(2))).nodes == 400
        assert pool.restarts == 1


async def test_a_frozen_engine_fails_the_health_check_and_is_replaced(engine_path: Path) -> None:
    """A process that is alive but answers nothing (suspended) is caught by the isready check before it is lent."""
    async with EnginePool(1, path=engine_path, book=False, hash_mb=8, health_timeout=0.5) as pool:
        async with pool.acquire() as client:
            frozen = client.pid
        assert frozen is not None
        psutil.Process(frozen).suspend()
        try:
            async with asyncio.timeout(30):
                assert (await pool.run(lambda c: c.perft(2))).nodes == 400
            assert pool.restarts == 1
            assert pool.clients[0].pid != frozen
        finally:
            with contextlib.suppress(psutil.NoSuchProcess):
                psutil.Process(frozen).kill()


async def test_an_engine_killed_while_idle_is_replaced(engine_path: Path) -> None:
    async with EnginePool(1, path=engine_path, book=False, hash_mb=8) as pool:
        async with pool.acquire() as client:
            old_pid = client.pid
        assert client._proc is not None
        client._proc.kill()  # the process dies between two requests
        await client._proc.wait()
        async with pool.acquire() as again:
            assert again.pid != old_pid
            assert (await again.perft(1)).nodes == 20
        assert pool.restarts == 1


async def test_a_command_error_keeps_the_engine(engine_path: Path) -> None:
    async with EnginePool(1, path=engine_path, book=False, hash_mb=8) as pool:
        pid = await pool.run(lambda c: asyncio.sleep(0, result=c.pid))
        with pytest.raises(EngineError, match="illegal move"):
            await pool.run(lambda c: c.analyze_move("e2e5", depth=2))
        assert await pool.run(lambda c: asyncio.sleep(0, result=c.pid)) == pid
        assert pool.restarts == 0


async def test_backpressure_rejects_callers_beyond_the_waiting_limit(engine_path: Path) -> None:
    async with EnginePool(1, path=engine_path, book=False, hash_mb=8, max_waiting=1) as pool:
        release = asyncio.Event()

        async def hold(client: EngineClient) -> int:
            await release.wait()
            return (await client.perft(1)).nodes

        holder = asyncio.create_task(pool.run(hold))
        await asyncio.sleep(0.05)
        waiter = asyncio.create_task(pool.run(lambda c: c.perft(2)))
        await asyncio.sleep(0.05)
        assert pool.waiting == 1
        with pytest.raises(EnginePoolFull, match="1 callers are already waiting"):
            async with asyncio.timeout(5):  # must be refused at once, never queued
                await pool.run(lambda c: c.perft(1))
        release.set()
        assert await holder == 20
        assert (await waiter).nodes == 400
        assert pool.waiting == 0


async def test_a_cancelled_waiter_leaves_the_queue(engine_path: Path) -> None:
    async with EnginePool(1, path=engine_path, book=False, hash_mb=8, max_waiting=1) as pool:
        async with pool.acquire():
            waiter = asyncio.create_task(pool.run(lambda c: c.perft(1)))
            await asyncio.sleep(0.05)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert pool.waiting == 0
        assert (await pool.run(lambda c: c.perft(1))).nodes == 20


async def test_closed_pool_and_bad_arguments(engine_path: Path) -> None:
    pool = EnginePool(2, path=engine_path, book=False, hash_mb=8)
    await pool.start()
    pids = [c.pid for c in pool.clients]
    assert len(set(pids)) == 2
    await pool.close()
    assert all(not c.running for c in pool.clients)
    with pytest.raises(EngineError, match="closed"):
        await pool.run(lambda c: c.perft(1))
    with pytest.raises(ValueError, match="size"):
        EnginePool(0, path=engine_path)
    with pytest.raises(ValueError, match="max_waiting"):
        EnginePool(1, path=engine_path, max_waiting=-1)


async def test_start_failure_quits_the_started_engines(tmp_path: Path) -> None:
    fake = tmp_path / "not_an_engine.exe"
    fake.write_bytes(b"not an executable")
    fake.chmod(0o755)
    pool = EnginePool(2, path=fake, book=False)
    with pytest.raises(OSError, match=r"WinError (193|216)|[Ee]xec format error"):  # not an executable: Windows / POSIX
        await pool.start()
    assert all(not c.running for c in pool.clients)
    with pytest.raises(EngineError, match="closed"):
        await pool.run(lambda c: c.perft(1))
