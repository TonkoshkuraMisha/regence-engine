"""Shared fixtures: locate the compiled engine and provide a running client."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from regence_sdk import EngineClient, EngineNotFoundError, find_engine_binary


@pytest.fixture(scope="session")
def engine_path() -> Path:
    try:
        return find_engine_binary()
    except EngineNotFoundError as e:
        pytest.fail(str(e), pytrace=False)


@pytest.fixture
async def engine(engine_path: Path) -> AsyncIterator[EngineClient]:
    client = EngineClient(engine_path, hash_mb=16, command_timeout=120.0)
    await client.start()
    try:
        yield client
    finally:
        await client.quit()
