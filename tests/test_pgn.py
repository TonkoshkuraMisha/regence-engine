"""M12: `replay` (ARCHITECTURE §6.2) and PGN import/export in the SDK (§7, `regence_sdk/pgn.py`)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from regence_sdk import (
    CoachInterpreter,
    EngineClient,
    EngineCommandError,
    MoveClassification,
    PgnError,
    PgnGame,
    PgnMove,
    coach_game,
    load_profile,
    parse_pgn,
    replay_game,
    write_pgn,
)

DATA = Path(__file__).parent / "data"
STARTPOS = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
FOOLS_MATE = ["f3", "e5", "g4", "Qh4#"]
# Scholar's mate with Black's blunder 3...Nf6?? (3...g6 holds): a short game the coach must flag.
SCHOLAR = '[Event "t"]\n[Result "1-0"]\n\n1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0\n'


# ------------------------------------------------------------------------------------------ engine: replay


async def _fen_after(engine: EngineClient, fen: str | None, moves: list[str]) -> str:
    await engine.set_position(fen, moves)
    return await engine.current_fen()


async def test_replay_san_gives_uci_san_and_positions(engine: EngineClient) -> None:
    r = await engine.replay(["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6", "dxc6", "O-O"])
    assert r.fen == STARTPOS
    assert [p.uci for p in r.plies] == ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5c6", "d7c6", "e1g1"]
    assert [p.san for p in r.plies][-3:] == ["Bxc6", "dxc6", "O-O"]
    for i, ply in enumerate(r.plies):
        assert ply.fen == await _fen_after(engine, None, [p.uci for p in r.plies[: i + 1]])
    assert r.outcome is None


async def test_replay_accepts_uci_annotations_and_zero_castling(engine: EngineClient) -> None:
    moves = ["e2e4", "e5", "Nf3!", "Nc6?!", "Bc4", "Bc5!!", "0-0", "Nf6??"]
    r = await engine.replay(moves)
    assert [p.uci for p in r.plies] == ["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "f8c5", "e1g1", "g8f6"]
    assert [p.san for p in r.plies] == ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "O-O", "Nf6"]


async def test_replay_reports_check_marks_and_checkmate(engine: EngineClient) -> None:
    r = await engine.replay(FOOLS_MATE)
    assert r.plies[-1].san == "Qh4#"
    assert r.plies[-1].uci == "d8h4"
    assert r.outcome == "checkmate"
    check = await engine.replay(["e4", "f6", "Qh5"])
    assert check.plies[-1].san == "Qh5+"
    assert check.outcome is None


async def test_replay_promotion_en_passant_and_disambiguation(engine: EngineClient) -> None:
    promo = await engine.replay(["b8=Q"], fen="4k3/1P6/8/8/8/8/8/4K3 w - - 0 1")
    assert (promo.plies[0].uci, promo.plies[0].san) == ("b7b8q", "b8=Q+")
    under = await engine.replay(["b7b8n"], fen="4k3/1P6/8/8/8/8/8/4K3 w - - 0 1")
    assert under.plies[0].san == "b8=N"
    assert (await engine.replay(["b8N"], fen="4k3/1P6/8/8/8/8/8/4K3 w - - 0 1")).plies[0].uci == "b7b8n"
    long_castle = await engine.replay(["0-0-0"], fen="r3k3/8/8/8/8/8/8/4K3 b q - 0 1")
    assert (long_castle.plies[0].uci, long_castle.plies[0].san) == ("e8c8", "O-O-O")
    ep = await engine.replay(["exd6e.p."], fen="4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 2")
    assert ep.plies[0].uci == "e5d6"
    assert ep.plies[0].fen.startswith("4k3/8/3P4/8/8/8/8/4K3 b")
    knights = "4k3/8/8/8/8/8/8/1N2KN2 w - - 0 1"
    assert (await engine.replay(["Nbd2"], fen=knights)).plies[0].uci == "b1d2"
    assert (await engine.replay(["Nfd2"], fen=knights)).plies[0].uci == "f1d2"
    with pytest.raises(EngineCommandError, match="ply 1: illegal move Nd2"):
        await engine.replay(["Nd2"], fen=knights)


async def test_replay_outcomes(engine: EngineClient) -> None:
    stalemate = await engine.replay(["Qg6"], fen="7k/8/5K2/8/8/8/8/6Q1 w - - 0 1")
    assert stalemate.outcome == "stalemate"
    bare = await engine.replay(["Kxd2"], fen="4k3/8/8/8/8/8/3n4/4K3 w - - 0 1")
    assert bare.outcome == "insufficient_material"
    shuffle = ["Nf3", "Nf6", "Ng1", "Ng8"] * 2
    assert (await engine.replay(shuffle)).outcome == "threefold_repetition"
    fifty = await engine.replay(["Kd1"], fen="4k3/8/8/8/8/8/8/R3K3 w - - 99 80")
    assert fifty.outcome == "fifty_moves"


async def test_replay_marks_checks_and_quiet_positions(engine: EngineClient) -> None:
    plain = await engine.replay(["e4", "f6", "Qh5"])
    assert [p.check for p in plain.plies] == [False, False, True]
    assert all(p.quiet is None for p in plain.plies)
    r = await engine.replay(["e4", "e5", "Nf3", "Qg5"], quiet=True)
    assert [p.quiet for p in r.plies] == [True, True, True, False]  # after 2...Qg5 White wins the queen: Nxg5
    checked = await engine.replay(["e4", "f6", "Qh5"], quiet=True)
    assert (checked.plies[-1].check, checked.plies[-1].quiet) == (True, False)
    # The quiet flag does not depend on the engine's personality (always the neutral evaluation).
    await engine.apply_profile(load_profile("tal_attacker"))
    assert [p.quiet for p in (await engine.replay(["e4", "e5", "Nf3", "Qg5"], quiet=True)).plies] == [
        True,
        True,
        True,
        False,
    ]


async def test_replay_chess960_castling(engine: EngineClient) -> None:
    await engine.set_option("UCI_Chess960", True)
    fen = "bqnbrkrn/pppppppp/8/8/8/8/PPPPPPPP/BQNBRKRN w GEge - 0 1"
    r = await engine.replay(["O-O", "O-O"], fen=fen)  # king f1 and rook g1 swap places
    assert [p.san for p in r.plies] == ["O-O", "O-O"]
    assert [p.uci for p in r.plies] == ["f1g1", "f8g8"]  # king takes rook
    assert r.plies[-1].fen.startswith("bqnbrrkn/pppppppp/8/8/8/8/PPPPPPPP/BQNBRRKN w - -")


@pytest.mark.parametrize(
    "move",
    ["Nf4", "Zz9", "Ka9", "x", "=", "O-O-O-O", "e9", "Qxx4", "e7e8", "", "--", "Pe4", "exd6", "N", "a1=K"],
)
async def test_replay_rejects_bad_moves_and_keeps_the_position(engine: EngineClient, move: str) -> None:
    await engine.set_position(None, ["d2d4"])
    with pytest.raises(EngineCommandError, match="ply 2: illegal move"):
        await engine.replay(["e4", move or "''"])
    assert await engine.current_fen() == await _fen_after(engine, None, ["d2d4"])


async def test_replay_rejects_a_bad_fen(engine: EngineClient) -> None:
    with pytest.raises(EngineCommandError, match="invalid FEN"):
        await engine.replay(["e4"], fen="8/8/8/8/8/8/8/8 w - - 0 1")


async def test_replay_does_not_change_the_position(engine: EngineClient) -> None:
    await engine.set_position(None, ["g1f3"])
    before = await engine.current_fen()
    await engine.replay(["e4", "e5"])
    assert await engine.current_fen() == before


# ------------------------------------------------------------------------------------------ PGN text


def test_parse_reads_tags_moves_comments_nags_and_result() -> None:
    text = (
        '[Event "Club \\"A\\" \\\\ B"]\n[White "Tal"]\n[Black "Botvinnik"]\n[Result "1/2-1/2"]\n\n'
        "{Opening comment} 1. e4 {best by test} {second} e5 2. Nf3!? $14 (2. f4 exf4 (2... d5)) Nc6 ; rest\n"
        "3. Bb5 a6?? 1/2-1/2\n"
    )
    (g,) = parse_pgn(text)
    assert g.tags == (("Event", 'Club "A" \\ B'), ("White", "Tal"), ("Black", "Botvinnik"), ("Result", "1/2-1/2"))
    assert g.tag("White") == "Tal"
    assert g.tag("Site") is None
    assert g.comment == "Opening comment"
    assert [m.san for m in g.moves] == ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"]
    assert g.moves[0].comments == ("best by test", "second")
    assert g.moves[2].nags == (5, 14)
    assert g.moves[3].comments == ("rest",)
    assert g.moves[5].nags == (4,)
    assert g.result == "1/2-1/2"
    assert g.start_fen is None


def test_parse_keeps_castling_written_with_zeros() -> None:
    """A move number is digits followed by dots (or digits alone); "0-0" and "0-0-0" are castling moves."""
    (g,) = parse_pgn("1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. 0-0 0-0-0 5.O-O 5... O-O-O 6 Kh1 *")
    assert [m.san for m in g.moves] == ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "0-0", "0-0-0", "O-O", "O-O-O", "Kh1"]


async def test_zero_castling_from_pgn_replays(engine: EngineClient) -> None:
    (g,) = parse_pgn("1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. 0-0 Nf6 *")
    r = await replay_game(engine, g)
    assert [p.uci for p in r.plies][-2:] == ["e1g1", "g8f6"]


def test_parse_reads_several_games_and_the_fen_tag() -> None:
    text = (
        '[Event "a"]\n[Result "*"]\n\n1. d4 *\n\n'
        '[Event "b"]\n[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/8/4K2R w K - 0 1"]\n[Result "1-0"]\n\n1. O-O 1-0\n'
    )
    a, b = parse_pgn(text)
    assert [m.san for m in a.moves] == ["d4"]
    assert a.result == "*"
    assert b.start_fen == "4k3/8/8/8/8/8/8/4K2R w K - 0 1"


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ('[Event "x"\n\n1. e4 *\n', 1),
        ('[Event "x"]\n\n1. e4 {open comment *\n', 3),
        ('[Event "x"]\n\n1. e4 ( e5 *\n', 3),
        ('[Event "x"]\n\n1. e4 e5\n2. Nf3 ) *\n', 4),
        ('[Event "x"]\n\n1. e4 e5\n', 3),  # no result
        ('[Event "x"]\n[Result "1-0"]\n\n1. e4 0-1\n', 4),  # tag and movetext disagree
    ],
)
def test_parse_errors_name_the_line(text: str, line: int) -> None:
    with pytest.raises(PgnError, match=f"line {line}"):
        parse_pgn(text)


def test_write_formats_movetext() -> None:
    g = PgnGame(
        tags=(("Event", 'Say "hi"'), ("Result", "*")),
        comment="before",
        moves=(
            PgnMove(san="e4", comments=("king pawn",)),
            PgnMove(san="e5"),
            PgnMove(san="Nf3", nags=(1,), comments=("a } brace",)),
        ),
        result="0-1",
    )
    text = write_pgn(g)
    assert text.startswith('[Event "Say \\"hi\\""]\n[Result "0-1"]\n\n{before} 1. e4 {king pawn} 1... e5 2. Nf3 $1')
    assert "{a ) brace} 0-1\n\n" in text
    assert all(len(line) <= 80 for line in text.splitlines())
    black_first = PgnGame(
        tags=(("FEN", "4k3/8/8/8/8/8/8/4K3 b - - 0 30"), ("Result", "*")),
        moves=(PgnMove(san="Kd7"), PgnMove(san="Kd2")),
        result="*",
    )
    assert "30... Kd7 31. Kd2 *" in write_pgn(black_first)


def test_round_trip_on_fastchess_games() -> None:
    text = (DATA / "fastchess_games.pgn").read_text(encoding="utf-8")
    games = parse_pgn(text)
    assert len(games) == 4
    assert all(len(g.moves) > 10 for g in games)
    assert all(m.comments for g in games for m in g.moves)  # fastchess writes "{+0.31/15 0.2s}" per move
    written = "".join(write_pgn(g) for g in games)
    assert parse_pgn(written) == games
    assert max(len(line) for line in written.splitlines()) <= 80
    assert sum(len(line) > 70 for line in written.splitlines()) > 20  # lines are filled, not one move per line
    assert not any(re.search(r"\d+\.+$", line) for line in written.splitlines())  # a number stays with its move


async def test_fastchess_games_replay_to_their_ply_count(engine: EngineClient) -> None:
    for game in parse_pgn((DATA / "fastchess_games.pgn").read_text(encoding="utf-8")):
        r = await replay_game(engine, game)
        assert r.fen == game.start_fen
        assert len(r.plies) == int(game.tag("PlyCount") or 0)
        assert [p.san for p in r.plies] == [m.san for m in game.moves]


# ------------------------------------------------------------------------------------------ coached export


async def test_coach_game_annotates_every_move_and_flags_the_blunder(engine: EngineClient) -> None:
    (game,) = parse_pgn(SCHOLAR)
    coached = await coach_game(engine, game, depth=6, multipv=2)
    assert len(coached.explanations) == len(game.moves) == 7
    blunder = coached.explanations[5]
    assert blunder.played_san == "Nf6"
    assert blunder.classification == MoveClassification.BLUNDER
    assert coached.game.moves[5].nags == (4,)
    assert coached.game.moves[5].comments[-1] == " ".join(blunder.summary.split())
    for move, expl in zip(coached.game.moves, coached.explanations, strict=True):
        assert move.san.rstrip("+#") == expl.played_san.rstrip("+#")
        assert move.comments[-1] == " ".join(expl.summary.split())
    again = parse_pgn(write_pgn(coached.game))[0]
    assert again == coached.game


async def test_coach_game_one_side_keeps_original_comments(engine: EngineClient) -> None:
    (game,) = parse_pgn('[Result "*"]\n\n1. e4 {mine} e5 2. Nf3 Nc6 *\n')
    coached = await coach_game(engine, game, depth=4, side="black", coach=CoachInterpreter())
    assert [e.played_san for e in coached.explanations] == ["e5", "Nc6"]
    assert coached.game.moves[0].comments == ("mine",)
    assert len(coached.game.moves[1].comments) == 1
    assert coached.game.moves[2].comments == ()
