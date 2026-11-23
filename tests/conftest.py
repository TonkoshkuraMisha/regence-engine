"""Shared fixtures: locate the compiled engine and provide a running client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from raw_engine import RawEngine
from regence_sdk import EngineClient, EngineNotFoundError, find_engine_binary
from regence_sdk.engine_client import NO_WINDOW_FLAGS


@pytest.fixture(scope="session")
def engine_path() -> Path:
    try:
        return find_engine_binary()
    except EngineNotFoundError as e:
        pytest.fail(str(e), pytrace=False)


@pytest.fixture
async def engine(engine_path: Path) -> AsyncIterator[EngineClient]:
    client = EngineClient(engine_path, hash_mb=16, command_timeout=120.0, book=False)
    await client.start()
    try:
        yield client
    finally:
        await client.quit()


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
