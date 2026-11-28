"""A pool of engine processes for concurrent work (ARCHITECTURE §7, `EnginePool`).

Each client is lent to one caller at a time. Before it is lent it is checked (running and answering `isready`
in time) and restarted when it is not, so a hung or crashed engine costs only the request that met it. At most
`max_waiting` callers wait for a free client; the next one gets :class:`EnginePoolFull` at once (backpressure).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from types import TracebackType
from typing import Self, TypeVar

from .engine_client import EngineClient, EngineError

T = TypeVar("T")

DEFAULT_HEALTH_TIMEOUT_S = 5.0


class EnginePoolFull(EngineError):
    """Every client is busy and the waiting limit is reached: the caller should back off and retry later."""


class EnginePool:
    """``size`` engine processes; ``acquire()`` lends one exclusively, ``run(job)`` runs ``job(client)`` on one."""

    def __init__(
        self,
        size: int = 2,
        *,
        path: str | os.PathLike[str] | None = None,
        max_waiting: int | None = None,
        health_timeout: float = DEFAULT_HEALTH_TIMEOUT_S,
        hash_mb: int = 32,
        command_timeout: float = 300.0,
        book: bool | str | os.PathLike[str] = True,
    ) -> None:
        if size < 1:
            raise ValueError(f"size must be at least 1, got {size}")
        if max_waiting is not None and max_waiting < 0:
            raise ValueError(f"max_waiting must be >= 0, got {max_waiting}")
        self.size = size
        self.max_waiting = 4 * size if max_waiting is None else max_waiting
        self.health_timeout = health_timeout
        self.clients = [
            EngineClient(path, hash_mb=hash_mb, command_timeout=command_timeout, book=book) for _ in range(size)
        ]
        self.restarts = 0  # clients replaced because they were not healthy when lent
        self.waiting = 0  # callers waiting for a free client
        self._idle: asyncio.Queue[EngineClient] = asyncio.Queue()
        self._started = False
        self._closed = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> Self:
        """Starts every engine; if one fails, the others are quit and the pool is closed."""
        if self._closed:
            raise EngineError("the engine pool is closed")
        if self._started:
            return self
        results = await asyncio.gather(*(c.start() for c in self.clients), return_exceptions=True)
        failure = next((r for r in results if isinstance(r, BaseException)), None)
        if failure is not None:
            await self.close()
            raise failure
        for c in self.clients:
            self._idle.put_nowait(c)
        self._started = True
        return self

    async def close(self) -> None:
        """Quits every engine, also those lent out; later calls raise :class:`EngineError`."""
        self._closed = True
        await asyncio.gather(*(c.quit() for c in self.clients), return_exceptions=True)

    async def __aenter__(self) -> Self:
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    # ------------------------------------------------------------------ lending
    async def _healthy(self, client: EngineClient) -> EngineClient:
        if client.running:
            try:
                await asyncio.wait_for(client.is_ready(), self.health_timeout)
            except (EngineError, TimeoutError):
                pass  # the read poisoned the client: replace the process below
            else:
                return client
        await client.restart()
        self.restarts += 1
        return client

    @contextlib.asynccontextmanager
    async def acquire(self) -> AsyncIterator[EngineClient]:
        """Lends one healthy client for the duration of the ``async with`` block."""
        if self._closed or not self._started:
            raise EngineError("the engine pool is closed" if self._closed else "the engine pool is not started")
        if self._idle.empty() and self.waiting >= self.max_waiting:
            raise EnginePoolFull(
                f"all {self.size} engines are busy and {self.waiting} callers are already waiting (max_waiting)"
            )
        self.waiting += 1
        try:
            client = await self._idle.get()
        finally:
            self.waiting -= 1
        try:
            yield await self._healthy(client)
        finally:
            self._idle.put_nowait(client)  # always back, also after a failed restart: it is retried next time

    async def run(self, job: Callable[[EngineClient], Awaitable[T]]) -> T:
        """Runs ``job(client)`` on a lent client and returns its result."""
        async with self.acquire() as client:
            return await job(client)
