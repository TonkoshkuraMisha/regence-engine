"""Protocol version (ARCHITECTURE §6.2): reported by the engine, checked by the SDK at start."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import regence_sdk.engine_client as engine_client
from raw_engine import RawEngine
from regence_sdk import EngineClient, EngineError


async def test_engine_answers_protocol_with_one_json_line(raw: RawEngine) -> None:
    await raw.send("protocol")
    line, _ = await raw.expect("protocol ")
    assert line == 'protocol {"version":1,"minor":1}'
    assert json.loads(line[len("protocol ") :]) == {
        "version": engine_client.PROTOCOL_VERSION,
        "minor": engine_client.PROTOCOL_MINOR,
    }


async def test_protocol_rejects_parameters(raw: RawEngine) -> None:
    await raw.send("protocol 2")
    line, _ = await raw.expect("error ")
    assert json.loads(line[len("error ") :])["command"] == "protocol"


async def test_client_records_the_engine_protocol_version(engine: EngineClient) -> None:
    assert engine.protocol_version == engine_client.PROTOCOL_VERSION
    assert await engine.protocol() == engine_client.PROTOCOL_VERSION


async def test_client_refuses_an_engine_of_another_major_version(
    engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_client, "PROTOCOL_VERSION", 2)
    client = EngineClient(engine_path, hash_mb=16, book=False)
    with pytest.raises(EngineError, match=r"protocol version 1.*expects 2|expects 2.*protocol version 1"):
        await client.start()
    assert not client.running


async def test_client_refuses_an_engine_without_the_protocol_command(
    engine_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_client, "PROTOCOL_COMMAND", "protocol_before_1")  # an unknown command, like old engines
    client = EngineClient(engine_path, hash_mb=16, book=False)
    with pytest.raises(EngineError, match="does not report a protocol version"):
        await client.start()
    assert not client.running
