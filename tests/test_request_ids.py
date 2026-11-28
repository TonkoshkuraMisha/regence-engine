"""Request ids (ARCHITECTURE §6, protocol 1.1): `id <n> <command>` echoes `"id":n` as the first member of every JSON
reply of that command; the SDK numbers its requests and refuses a reply with another id."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import regence_sdk.engine_client as engine_client
from raw_engine import RawEngine
from regence_sdk import EngineClient, EngineError


def _payload(line: str) -> dict[str, object]:
    doc = json.loads(line.split(" ", 1)[1])
    assert isinstance(doc, dict)
    return doc


async def test_protocol_reports_a_minor_version_with_request_ids(raw: RawEngine) -> None:
    await raw.send("protocol")
    line, _ = await raw.expect("protocol ")
    assert json.loads(line[len("protocol ") :])["minor"] >= 1  # 1 = request ids; 2 added motifs (test_motifs.py)


@pytest.mark.parametrize(
    ("command", "keyword"),
    [
        ("perft 2", "perft"),
        ("eval_json", "eval_json"),
        ("see e2e4", "see"),
        ("protocol", "protocol"),
        ("allocs", "allocs"),
        ("book", "book"),
        ("replay startpos moves e4 e5", "replay"),
        ('set_personality json {"name":"x"}', "personality"),
        ("bot_sample seed 1 draws 1 weights 1 2", "bot_sample"),
    ],
)
async def test_synchronous_json_replies_echo_the_id_first(raw: RawEngine, command: str, keyword: str) -> None:
    await raw.send(f"id 42 {command}")
    line, _ = await raw.expect(keyword + " ")
    assert line.startswith(keyword + ' {"id":42,')
    assert _payload(line)["id"] == 42


@pytest.mark.parametrize(
    ("command", "keyword"),
    [
        ("analyze_move move e2e4 depth 4", "analyze_move"),
        ("analyse depth 4", "analysis"),
        ("explain e2e4 depth 4", "explain"),
        ("bench depth 2", "bench"),
    ],
)
async def test_replies_from_the_search_thread_echo_the_id(raw: RawEngine, command: str, keyword: str) -> None:
    await raw.send(f"id 9007199254740991 {command}")
    line, _ = await raw.expect(keyword + " ", 60.0)
    assert _payload(line)["id"] == 9007199254740991


async def test_errors_echo_the_id(raw: RawEngine) -> None:
    await raw.send("id 7 analyze_move move e2e5")
    line, _ = await raw.expect("error ")
    assert _payload(line) == {"id": 7, "command": "analyze_move", "message": "illegal move: e2e5"}


async def test_other_lines_are_unchanged_and_a_plain_command_has_no_id(raw: RawEngine) -> None:
    await raw.send("id 5 isready")
    line, _ = await raw.expect("readyok")
    assert line == "readyok"
    await raw.send("id 6 go depth 3")
    line, seen = await raw.expect("bestmove ")
    assert all('"id"' not in ln for ln in [*seen, line])
    await raw.send("perft 1")
    line, _ = await raw.expect("perft ")
    assert "id" not in _payload(line)


async def test_the_id_does_not_leak_into_the_next_command(raw: RawEngine) -> None:
    await raw.send("id 3 analyze_move move e2e4 depth 3")
    await raw.send("perft 1")
    first, _ = await raw.expect("analyze_move ", 60.0)
    second, _ = await raw.expect("perft ")
    assert _payload(first)["id"] == 3
    assert "id" not in _payload(second)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("id", "usage: id <0..9007199254740991> <command>"),
        ("id x perft 1", "usage: id <0..9007199254740991> <command>"),
        ("id -1 perft 1", "usage: id <0..9007199254740991> <command>"),
        ("id 9007199254740992 perft 1", "usage: id <0..9007199254740991> <command>"),
        ("id 1 id 2 perft 1", "a command may have only one id prefix"),
    ],
)
async def test_malformed_prefixes_run_nothing(raw: RawEngine, line: str, message: str) -> None:
    await raw.send(line)
    reply, _ = await raw.expect("error ")
    assert _payload(reply) == {"command": "id", "message": message}
    assert await raw.silent_for("perft ", 0.3)  # nothing ran


async def test_an_id_without_a_command(raw: RawEngine) -> None:
    await raw.send("id 11")
    reply, _ = await raw.expect("error ")
    assert _payload(reply) == {"id": 11, "command": "id", "message": "missing command"}


async def test_client_numbers_its_requests(engine: EngineClient) -> None:
    assert engine.protocol_minor == engine_client.PROTOCOL_MINOR >= 1
    before = engine.requests_sent
    await engine.perft(2)
    await engine.eval_json()
    assert engine.requests_sent == before + 2


async def test_client_without_ids_for_an_engine_of_minor_version_zero(engine_path: Path) -> None:
    client = EngineClient(engine_path, hash_mb=16, book=False)
    await client.start()
    try:
        client.protocol_minor = 0  # as if the engine were 0.2.0
        before = client.requests_sent
        assert (await client.perft(1)).nodes == 20
        assert client.requests_sent == before
    finally:
        await client.quit()


async def test_a_reply_with_another_id_poisons_the_client(engine: EngineClient) -> None:
    engine.requests_sent += 1000  # the next request id differs from the one the engine will be asked to echo
    real_send = engine._send

    async def send_with_wrong_id(line: str) -> None:
        if line.startswith("id "):
            _, _, rest = line.split(" ", 2)
            line = f"id 1 {rest}"
        await real_send(line)

    engine._send = send_with_wrong_id  # type: ignore[method-assign]  # test double for the pipe
    with pytest.raises(EngineError, match="reply id 1 does not match request id"):
        await engine.perft(1)
    assert not engine.running


async def test_an_error_with_another_id_poisons_the_client(engine: EngineClient) -> None:
    real_send = engine._send

    async def send_with_wrong_id(line: str) -> None:
        if line.startswith("id "):
            _, _, rest = line.split(" ", 2)
            line = f"id 999999 {rest}"
        await real_send(line)

    engine._send = send_with_wrong_id  # type: ignore[method-assign]  # test double for the pipe
    with pytest.raises(EngineError, match="does not match request id"):
        await engine.analyze_move("e2e5")
    assert not engine.running
    assert engine_client.PROTOCOL_MINOR >= 1
