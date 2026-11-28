"""Tactical motifs (ARCHITECTURE §6.7, M16): the `motifs` command, the `motifs` field of `analyze_move`, the SDK."""

from __future__ import annotations

import json

import pytest

import regence_sdk.engine_client as engine_client
from raw_engine import RawEngine
from regence_sdk import AnalyzeMoveResult, EngineClient, EngineCommandError, Motif, MotifsResult

FORK_FEN = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"
FORK = {
    "motif": "fork",
    "ply": 0,
    "side": "white",
    "move": "b5c7",
    "san": "Nc7+",
    "squares": ["c7", "a8", "e8"],
    "pieces": ["N", "r", "k"],
}
# Black to move; Rb2 leaves the back rank to Ra8+ and Rxb8#.
BACK_RANK_FEN = "6k1/5ppp/8/8/8/8/r7/R5K1 b - - 0 1"


def _payload(line: str, keyword: str) -> dict[str, object]:
    assert line.startswith(keyword + " ")
    data = json.loads(line[len(keyword) + 1 :])
    assert isinstance(data, dict)
    return data


async def test_motifs_command_reports_the_motifs_of_a_line(raw: RawEngine) -> None:
    await raw.send(f"position fen {FORK_FEN}")
    await raw.send("motifs moves b5c7 e8e7 c7a8")
    line, _ = await raw.expect("motifs ")
    assert line == (
        'motifs {"fen":"r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1","moves":["b5c7","e8e7","c7a8"],"quiet_moves":[],"motifs":['
        '{"motif":"fork","ply":0,"side":"white","move":"b5c7","san":"Nc7+","squares":["c7","a8","e8"],'
        '"pieces":["N","r","k"]}]}'
    )


async def test_motifs_accepts_san_and_keeps_the_position(raw: RawEngine) -> None:
    await raw.send(f"position fen {FORK_FEN}")
    await raw.send("motifs moves Nc7+ Ke7 Nxa8")
    data = _payload((await raw.expect("motifs "))[0], "motifs")
    assert data["moves"] == ["b5c7", "e8e7", "c7a8"]
    assert data["motifs"] == [FORK]
    await raw.send("d")
    assert (await raw.expect("fen "))[0] == f"fen {FORK_FEN}"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("motifs moves b5c7 e8e9", "ply 2: illegal move e8e9"),
        ("motifs moves Nb5", "ply 1: illegal move Nb5"),
        ("motifs foo", "unknown parameter: foo"),
        ("motifs quiet foo", "unknown parameter: foo"),
    ],
)
async def test_motifs_errors_name_the_problem(raw: RawEngine, command: str, message: str) -> None:
    await raw.send(f"position fen {FORK_FEN}")
    await raw.send(command)
    data = _payload((await raw.expect("error "))[0], "error")
    assert data["command"] == "motifs"
    assert message in str(data["message"])


async def test_motifs_quiet_continues_the_line_to_a_quiet_leaf(engine: EngineClient) -> None:
    # The fork without the capture of the rook is not confirmed; the quiescence search plays Nxa8.
    plain = await engine.motifs(["b5c7", "e8e7"], fen=FORK_FEN)
    assert plain.quiet_moves == []
    assert plain.motifs == []
    quiet = await engine.motifs(["b5c7", "e8e7"], fen=FORK_FEN, quiet=True)
    assert quiet.moves == ["b5c7", "e8e7"]
    assert quiet.quiet_moves[0] == "c7a8"
    assert quiet.motifs == [Motif.model_validate(FORK)]


async def test_motifs_without_moves_is_empty(raw: RawEngine) -> None:
    await raw.send("position startpos")
    for command in ("motifs", "motifs moves"):
        await raw.send(command)
        data = _payload((await raw.expect("motifs "))[0], "motifs")
        assert data["moves"] == []
        assert data["motifs"] == []


async def test_protocol_minor_2_announces_motifs(raw: RawEngine) -> None:
    await raw.send("protocol")
    line = (await raw.expect("protocol "))[0]
    assert json.loads(line[len("protocol ") :])["minor"] >= 2  # 3 added the tablebase verdict (test_syzygy.py)
    assert engine_client.PROTOCOL_MINOR >= 2


async def test_client_motifs(engine: EngineClient) -> None:
    result = await engine.motifs(["b5c7", "e8e7", "c7a8"], fen=FORK_FEN)
    assert isinstance(result, MotifsResult)
    assert result.motifs == [Motif.model_validate(FORK)]
    assert result.fen == FORK_FEN
    with pytest.raises(EngineCommandError, match="ply 1"):
        await engine.motifs(["e2e4"], fen=FORK_FEN)


async def test_analyze_move_names_the_tactic_the_played_move_allows(engine: EngineClient) -> None:
    result = await engine.analyze_move("a2b2", BACK_RANK_FEN, depth=6)
    assert result.motifs is not None
    played = {(m.motif, m.side) for m in result.motifs.played}
    assert {("mate", "white"), ("back_rank_mate", "white")} <= played
    mate = next(m for m in result.motifs.played if m.motif == "back_rank_mate")
    assert mate.squares == ["g8", "b8"]
    assert mate.pieces == ["k", "R"]
    assert mate.san == "Rxb8#"
    # The motif's move is the move of its ply in the played line (the PV, then the quiescence extension).
    assert result.played.pv[mate.ply] == mate.move


async def test_analyze_move_best_move_has_equal_lines(engine: EngineClient) -> None:
    result = await engine.analyze_move("a1a8", "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1", depth=4)
    assert result.is_best
    assert result.motifs is not None
    assert result.motifs.best == result.motifs.played
    assert [m.motif for m in result.motifs.best] == ["mate", "back_rank_mate"]


def test_analyze_move_result_of_an_older_engine_has_no_motifs() -> None:
    # Engines before protocol 1.2 send no "motifs" member; the SDK still reads their replies.
    assert "motifs" in AnalyzeMoveResult.model_fields
    assert AnalyzeMoveResult.model_fields["motifs"].default is None


def test_motif_names_are_exactly_the_spec_table() -> None:
    from regence_sdk.schemas import MOTIF_NAMES

    assert MOTIF_NAMES == (
        "hanging_piece",
        "fork",
        "pin",
        "skewer",
        "discovered_attack",
        "discovered_check",
        "double_check",
        "removal_of_defender",
        "deflection",
        "attraction",
        "trapped_piece",
        "mate",
        "back_rank_mate",
        "smothered_mate",
        "intermezzo",
        "x_ray",
        "overloaded_defender",
    )
    with pytest.raises(ValueError, match="motif"):
        Motif.model_validate(FORK | {"motif": "zwischenzug"})


async def test_pieces_name_the_captured_piece_and_empty_squares(engine: EngineClient) -> None:
    hanging = await engine.motifs(["d1d5"], fen="4k3/8/8/3n4/8/8/8/3RK3 w - - 0 1")
    assert [(m.motif, m.squares, m.pieces) for m in hanging.motifs] == [("hanging_piece", ["d5"], ["n"])]
    # Deflection: the sacrifice square holds the defender that took it, z (h5) the queen it no longer guards.
    deflection = await engine.motifs(["a4e4", "f6e4", "e2h5"], fen="4k3/8/5n2/7q/R7/8/4B3/6K1 w - - 0 1")
    assert [(m.squares, m.pieces) for m in deflection.motifs if m.motif == "deflection"] == [(["e4", "h5"], ["R", "q"])]


async def test_analyze_move_reports_the_threat_of_a_pass(engine: EngineClient) -> None:
    await engine.new_game()
    result = await engine.analyze_move("h7h6", "r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1", depth=6)
    assert result.threat is not None
    assert (result.threat.move, result.threat.san) == ("b5c7", "Nc7+")
    assert result.threat.pv[0] == "b5c7"
    assert result.threat.gain_cp == result.best.normalized_cp + (
        result.threat.score_cp if result.threat.mate is None else 0
    )
    assert [(m.motif, m.ply, m.side) for m in result.threat.motifs][:1] == [("fork", 0, "white")]
    # In check a pass is illegal: no threat.
    in_check = await engine.analyze_move("e1e2", "4k3/8/8/8/8/8/4q3/4K3 w - - 0 1", depth=4)
    assert in_check.threat is None
