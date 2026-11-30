"""Typical at your level (ARCHITECTURE §7, M18): how often players of the player's band chose the move (human book)."""

from __future__ import annotations

from pathlib import Path

from regence_sdk import CoachInterpreter, EngineClient
from regence_sdk.schemas import BookMove, BookResult, TypicalMove

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
MIDDLEGAME = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP3PPP/R2QKB1R w KQ - 0 9"  # far out of the 16-ply book


def _book(band: int | None, total: int, moves: list[tuple[str, str, int]]) -> BookResult:
    return BookResult(
        loaded=band is not None,
        band=band,
        total=total,
        moves=[BookMove(move=m, san=s, count=c) for m, s, c in moves],
    )


OWN = _book(1400, 200, [("e2e4", "e4", 90), ("d2d4", "d4", 70), ("g1f3", "Nf3", 40)])
STRONG = _book(2200, 1000, [("d2d4", "d4", 450), ("e2e4", "e4", 400), ("c2c4", "c4", 150)])


def test_typical_shares_and_the_stronger_players_move() -> None:
    t = CoachInterpreter(language="uk", player_elo=1500).typical("e2e4", OWN, STRONG)
    assert t == TypicalMove(
        band=1400,
        games=200,
        share=45,
        strong_band=2200,
        strong_move="d2d4",
        strong_san="d4",
        strong_share=45,
        message="Так грають 45 % гравців вашого рівня. Гравці від 2200 (Lichess) найчастіше обирають d4 (45 %).",
    )
    en = CoachInterpreter(player_elo=1500).typical("d2d4", OWN, STRONG)
    assert en is not None
    assert (
        en.message
        == "At your level 35 % of players play this. Players rated 2200+ (Lichess) also choose it most often (45 %)."
    )


def test_typical_edge_cases() -> None:
    coach = CoachInterpreter(language="uk", player_elo=1500)
    unknown = coach.typical("a2a3", OWN, STRONG)
    assert unknown is not None
    assert unknown.share == 0
    assert unknown.message.startswith("Гравці вашого рівня так майже не грають.")
    assert coach.typical("e2e4", _book(1400, 29, [("e2e4", "e4", 29)]), STRONG) is None  # too few games
    assert coach.typical("e2e4", _book(None, 0, []), _book(None, 0, [])) is None  # no book loaded
    same_band = coach.typical("e2e4", STRONG, STRONG)  # the player is in the top band already
    assert same_band is not None
    assert same_band.strong_band is None
    assert same_band.message == "Так грають 40 % гравців вашого рівня."
    thin = coach.typical("e2e4", OWN, _book(2200, 10, [("d2d4", "d4", 10)]))
    assert thin is not None
    assert thin.strong_move is None  # the top band has too few games to say what it plays


async def test_explain_move_asks_the_book_for_a_rated_player(engine_path: Path) -> None:
    async with EngineClient(engine_path, hash_mb=16, book=True) as engine:  # the test fixture runs without a book
        await _rated_player(engine)


async def _rated_player(engine: EngineClient) -> None:
    own = await engine.book(START, elo=1500)
    assert own.loaded, "the human book ships with the SDK"
    await engine.new_game()  # each analysis from an empty table, so the two can be compared
    e = await CoachInterpreter(player_elo=1500).explain_move(engine, "e2e4", START, depth=6)
    assert e.typical is not None
    count = next(m.count for m in own.moves if m.move == "e2e4")
    assert e.typical.band == own.band
    assert e.typical.share == round(100 * count / own.total)
    assert e.summary.endswith(e.typical.message)
    # Without a rating, or out of book, nothing is added.
    await engine.new_game()
    plain = await CoachInterpreter().explain_move(engine, "e2e4", START, depth=6)
    assert plain.typical is None
    assert plain.summary == e.summary[: -len(e.typical.message) - 1]
    out = await CoachInterpreter(player_elo=1500).explain_move(engine, "a2a3", MIDDLEGAME, depth=6)
    assert out.typical is None
