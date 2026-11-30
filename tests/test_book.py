"""M11: human opening book per rating band (ARCHITECTURE §5.6, `tools/book.py`, `BookFile`, `book`).

The file format and keys are shared by the Python builder and the engine, so most tests write a book in Python and
read it back through the engine.
"""

from __future__ import annotations

import gzip
import json
import random
import struct
from collections import Counter
from pathlib import Path

import pytest
import zstandard

from raw_engine import RawEngine
from regence_sdk import BotProfile, BotSelector, EngineClient, EngineCommandError
from regence_sdk import engine_client as engine_client_module
from regence_sdk.bot_selector import SplitMix64
from tools.book import (
    DEFAULT_BANDS,
    MAGIC,
    BookCounter,
    BookData,
    BookFormatError,
    accept_game,
    band_index,
    band_label,
    build_book,
    code_uci,
    decode_book,
    encode_book,
    fen_key,
    fnv1a64,
    game_duration,
    iter_games,
    main,
    move_code,
    read_book,
    san_moves,
    write_book,
)

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
START_KEY = fen_key(START_FEN)
MIDDLEGAME = "r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8"


# --------------------------------------------------------------------------- keys, codes, bands
def test_fnv1a64_matches_the_reference_vectors() -> None:
    assert fnv1a64(b"") == 0xCBF29CE484222325
    assert fnv1a64(b"a") == 0xAF63DC4C8601EC8C
    assert fnv1a64(b"foobar") == 0x85944171F73967E8


def test_fen_key_hashes_the_first_four_fields() -> None:
    assert fnv1a64(b"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -") == START_KEY
    assert fen_key("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 7 30") == START_KEY
    assert fen_key("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR  w  KQkq  -") == START_KEY
    assert fen_key("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 1") != START_KEY
    with pytest.raises(ValueError, match="FEN"):
        fen_key("8/8/8 w")


def test_move_codes_round_trip() -> None:
    assert move_code("a1a1") == 0
    assert move_code("e2e4") == 12 | 28 << 6
    assert move_code("e7e8q") == 52 | 60 << 6 | 4 << 12
    assert move_code("h2h1n") == 15 | 7 << 6 | 1 << 12
    for uci in ["e2e4", "e1g1", "e7e8q", "b2a1r", "g7g8b", "h2h1n", "a1h8"]:
        assert code_uci(move_code(uci)) == uci
    for bad in ["", "e2", "e2e9", "i2e4", "e7e8k", "e2e4qq", "E2E4"]:
        with pytest.raises(ValueError, match="move"):
            move_code(bad)
    for bad_code in [5 << 12, 7 << 12, 1 << 15]:
        with pytest.raises(ValueError, match="move code"):
            code_uci(bad_code)


def test_band_index_uses_lower_bounds() -> None:
    assert DEFAULT_BANDS == (1000, 1400, 1800, 2200)
    assert [band_index(r, DEFAULT_BANDS) for r in [400, 999, 1000, 1399, 1400, 1799, 1800, 2199, 2200, 3000]] == [
        0,
        0,
        0,
        0,
        1,
        1,
        2,
        2,
        3,
        3,
    ]
    assert band_index(1500, (1500,)) == 0


def test_band_labels_name_the_ratings_of_each_band() -> None:
    assert [band_label(b, DEFAULT_BANDS) for b in range(4)] == ["<1400", "1400-1799", "1800-2199", "2200+"]
    assert band_label(0, (1500,)) == "all"


# --------------------------------------------------------------------------- PGN filtering
def test_game_duration_estimates_forty_moves() -> None:
    assert game_duration("180+0") == 180
    assert game_duration("180+2") == 260
    assert game_duration("60+0") == 60
    assert game_duration("600") == 600
    for bad in ["-", "", "abc", "180+x", "+2"]:
        assert game_duration(bad) is None


def _tags(**extra: str) -> dict[str, str]:
    tags = {"Event": "Rated Blitz game", "WhiteElo": "1500", "BlackElo": "1320", "TimeControl": "180+0"}
    tags.update(extra)
    return tags


def test_accept_game_returns_both_ratings_of_a_standard_rated_game() -> None:
    assert accept_game(_tags(), 180) == (1500, 1320)
    assert accept_game(_tags(Variant="Standard"), 180) == (1500, 1320)
    assert accept_game(_tags(TimeControl="60+0"), 180) is None
    assert accept_game(_tags(TimeControl="60+0"), 60) == (1500, 1320)
    assert accept_game(_tags(TimeControl="-"), 0) is None
    assert accept_game(_tags(Variant="Chess960"), 180) is None
    assert accept_game(_tags(FEN=START_FEN, SetUp="1"), 180) is None
    assert accept_game(_tags(WhiteElo="?"), 180) is None
    without = _tags()
    del without["BlackElo"]
    assert accept_game(without, 180) is None


LICHESS_MOVETEXT = (
    "1. e4 { [%eval 0.17] [%clk 0:03:00] } 1... c5 { [%clk 0:03:00] } 2. Nf3?! { [%clk 0:02:58] } "
    "2... d6 $6 { [%clk 0:02:57] } 3. d4 cxd4 4. Nxd4 Nf6 5. Nc3 a6 6. Be3 e5 7. Nb3 Be6 8. f3 Be7 1-0"
)


def test_san_moves_reads_lichess_movetext() -> None:
    assert san_moves(LICHESS_MOVETEXT, 6) == ["e4", "c5", "Nf3", "d6", "d4", "cxd4"]
    assert san_moves(LICHESS_MOVETEXT, 100)[-1] == "Be7"  # type: ignore[index]  # a list: no variation
    assert san_moves("1. e4 e5 1/2-1/2", 16) == ["e4", "e5"]
    assert san_moves("*", 16) == []
    assert san_moves("1. e4 (1. d4 d5) e5 *", 16) is None  # variations: not a database game


def test_iter_games_splits_a_pgn_stream() -> None:
    text = (
        '[Event "a"]\n[WhiteElo "1500"]\n\n1. e4 e5\n2. Nf3 1-0\n\n\n'
        '[Event "b"]\n[Note "x \\"y\\""]\n\n1. d4 { comment\nover lines } d5 0-1\n'
    )
    games = list(iter_games(text.splitlines(keepends=True)))
    assert [g.tags["Event"] for g in games] == ["a", "b"]
    assert games[0].tags["WhiteElo"] == "1500"
    assert games[1].tags["Note"] == 'x "y"'
    assert san_moves(games[0].movetext, 16) == ["e4", "e5", "Nf3"]
    assert san_moves(games[1].movetext, 16) == ["d4", "d5"]


# --------------------------------------------------------------------------- file format
def _book(counts: dict[tuple[int, int, int], int], bounds: tuple[int, ...] = DEFAULT_BANDS) -> BookData:
    return BookData(bounds=bounds, max_ply=16, counts=counts)


def test_book_file_round_trips(tmp_path: Path) -> None:
    data = _book({(START_KEY, 1, move_code("e2e4")): 30, (START_KEY, 1, move_code("d2d4")): 10, (5, 0, 0): 1})
    raw = encode_book(data)
    assert raw[:8] == MAGIC
    assert len(raw) == 24 + 4 * 4 + 16 * 3
    assert decode_book(raw) == data
    path = tmp_path / "x.rgbook"
    write_book(path, data)
    assert read_book(path) == data


def _header(bounds: list[int], n: int) -> bytes:
    return MAGIC + struct.pack(f"<I{len(bounds)}iIQ", len(bounds), *bounds, 16, n)


def _entry(key: int, code: int, band: int, count: int, pad: int = 0) -> bytes:
    return struct.pack("<QHBBI", key, code, band, pad, count)


BAD_FILES: dict[str, bytes] = {
    "magic": b"RGNBOOK0" + _header([1000], 0)[8:],
    "truncated header": MAGIC + b"\x01\x00",
    "no bands": _header([], 0),
    "too many bands": _header(list(range(17)), 0),
    "bands not increasing": _header([1400, 1400], 0),
    "size": _header([1000], 1),
    "trailing bytes": _header([1000], 0) + b"\x00",
    "band out of range": _header([1000], 1) + _entry(1, 0, 1, 1),
    "zero count": _header([1000], 1) + _entry(1, 0, 0, 0),
    "promotion code": _header([1000], 1) + _entry(1, 5 << 12, 0, 1),
    "padding": _header([1000], 1) + _entry(1, 0, 0, 1, pad=1),
    "unsorted": _header([1000], 2) + _entry(2, 0, 0, 1) + _entry(1, 0, 0, 1),
    "duplicate": _header([1000], 2) + _entry(1, 0, 0, 1) + _entry(1, 0, 0, 1),
}


@pytest.mark.parametrize("name", sorted(BAD_FILES))
def test_decode_rejects_malformed_files(name: str) -> None:
    with pytest.raises(BookFormatError):
        decode_book(BAD_FILES[name])


# --------------------------------------------------------------------------- counting
def test_counter_counts_by_the_movers_band_and_prunes_singletons() -> None:
    counter = BookCounter(DEFAULT_BANDS, prune_every=3)
    after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    counter.add_game([START_FEN, after_e4], ["e2e4", "e7e5"], 1500, 1100)
    counter.add_game([START_FEN, after_e4], ["e2e4", "c7c5"], 1450, 1700)
    assert counter.games == 2
    counter.add_game([START_FEN], ["d2d4"], 2500, 900)  # third game: singletons are pruned after it
    data = counter.finish(min_count=1)
    assert data.counts == {(START_KEY, 1, move_code("e2e4")): 2}
    counter.add_game([START_FEN], ["g1f3"], 2500, 900)
    assert counter.finish(min_count=2).counts == {(START_KEY, 1, move_code("e2e4")): 2}
    assert counter.finish(min_count=1).counts[(START_KEY, 3, move_code("g1f3"))] == 1


# --------------------------------------------------------------------------- engine: BookFile and book
async def _write_start_book(tmp_path: Path, engine: EngineClient) -> Path:
    after_e4 = (await engine.replay(["e4"])).plies[0].fen
    data = _book(
        {
            (START_KEY, 1, move_code("e2e4")): 30,
            (START_KEY, 1, move_code("d2d4")): 10,
            (START_KEY, 1, move_code("e2e5")): 50,  # illegal there: ignored
            (START_KEY, 3, move_code("c2c4")): 7,
            (fen_key(after_e4), 1, move_code("c7c5")): 4,
        }
    )
    path = tmp_path / "start.rgbook"
    write_book(path, data)
    return path


async def test_book_command_lists_the_moves_of_a_band(engine: EngineClient, tmp_path: Path) -> None:
    path = await _write_start_book(tmp_path, engine)
    empty = await engine.book()
    assert (empty.loaded, empty.band, empty.total, empty.moves) == (False, None, 0, [])

    await engine.load_book(path)
    r = await engine.book(elo=1500)
    assert r.loaded is True
    assert r.band == 1400
    assert [(m.move, m.san, m.count) for m in r.moves] == [("e2e4", "e4", 30), ("d2d4", "d4", 10)]
    assert r.total == 40
    assert [m.move for m in (await engine.book(elo=2500)).moves] == ["c2c4"]
    assert (await engine.book(elo=700)).moves == []
    assert (await engine.book(elo=700)).band == 1000
    assert [m.move for m in (await engine.book(moves=["e2e4"], elo=1400)).moves] == ["c7c5"]
    assert (await engine.book(MIDDLEGAME, elo=1500)).moves == []

    await engine.set_option("TargetElo", 2300)
    assert [m.move for m in (await engine.book()).moves] == ["c2c4"]

    await engine.load_book(None)
    assert (await engine.book()).loaded is False


async def test_bookfile_is_validated_and_announced(raw: RawEngine, tmp_path: Path) -> None:
    good = tmp_path / "good.rgbook"
    write_book(good, _book({(START_KEY, 0, move_code("e2e4")): 3}))
    bad = tmp_path / "bad.rgbook"
    bad.write_bytes(BAD_FILES["unsorted"])
    options = await raw.uci()
    assert "option name BookFile type string default <empty>" in options

    await raw.send(f"setoption name BookFile value {good}")
    assert any(line == "info string BookFile 1 entries, 4 bands" for line in await raw.sync())
    for path in [bad, tmp_path / "missing.rgbook"]:
        await raw.send(f"setoption name BookFile value {path}")
        line, _ = await raw.expect("error ")
        assert json.loads(line[len("error ") :])["command"] == "setoption"
        await raw.send("book")
        reply, _ = await raw.expect("book ")
        assert json.loads(reply[len("book ") :])["loaded"] is False
        await raw.send(f"setoption name BookFile value {good}")
        await raw.sync()
    for empty in ["<empty>", ""]:
        await raw.send(f"setoption name BookFile value {empty}".rstrip())
        await raw.sync()
        await raw.send("book")
        reply, _ = await raw.expect("book ")
        assert json.loads(reply[len("book ") :])["loaded"] is False
        await raw.send(f"setoption name BookFile value {good}")
        await raw.sync()
    await raw.send("book elo x")
    line, _ = await raw.expect("error ")
    assert json.loads(line[len("error ") :])["command"] == "book"


async def test_bot_plays_book_moves_in_proportion_to_their_counts(raw: RawEngine, tmp_path: Path) -> None:
    path = tmp_path / "start.rgbook"
    write_book(path, _book({(START_KEY, 1, move_code("e2e4")): 30, (START_KEY, 1, move_code("d2d4")): 10}))
    for line in [
        f"setoption name BookFile value {path}",
        "setoption name BotMode value true",
        "setoption name TargetElo value 1500",
        "setoption name BotSeed value 11",
        "position startpos",
    ]:
        await raw.send(line)
    await raw.sync()

    played: Counter[str] = Counter()
    n = 400
    for _ in range(n):
        await raw.send("go depth 3")
        best, before = await raw.expect("bestmove ")
        assert not any(line.startswith("info depth") for line in before)  # no search
        info = [line for line in before if line.startswith("info string book move")]
        move = best.split()[1]
        assert info == [f"info string book move {move} count {30 if move == 'e2e4' else 10} of 40 band 1400"]
        assert best == f"bestmove {move}"
        played[move] += 1
    assert set(played) == {"e2e4", "d2d4"}
    sigma = (0.75 * 0.25 / n) ** 0.5
    assert abs(played["e2e4"] / n - 0.75) <= 4 * sigma

    # Reproducible with the same seed.
    async def sequence() -> list[str]:
        await raw.send("setoption name BotSeed value 11")
        await raw.sync()
        out = []
        for _ in range(12):
            await raw.send("go depth 3")
            out.append((await raw.expect("bestmove "))[0])
        return out

    assert await sequence() == await sequence()


async def test_book_is_not_used_outside_bot_play(raw: RawEngine, tmp_path: Path) -> None:
    path = tmp_path / "start.rgbook"
    write_book(path, _book({(START_KEY, 1, move_code("a2a3")): 30}))
    await raw.send(f"setoption name BookFile value {path}")
    await raw.send("setoption name TargetElo value 1500")
    await raw.send("position startpos")
    await raw.sync()

    async def go(command: str) -> list[str]:
        await raw.send(command)
        if "infinite" in command or "ponder" in command:
            await raw.expect("info depth 2")
            await raw.send("stop")
        best, before = await raw.expect("bestmove ", 30.0)
        return [*before, best]

    out = await go("go depth 2")  # bot mode off
    assert not any("book move" in line for line in out)
    await raw.send("setoption name BotMode value true")
    await raw.sync()
    assert any(line.startswith("info string book move a2a3") for line in await go("go depth 2"))
    for command in ["go infinite", "go ponder", "go depth 2 searchmoves e2e4 d2d4"]:
        out = await go(command)
        assert not any("book move" in line for line in out), command
        assert any(line.startswith("info depth") for line in out), command
    await raw.send(f"position fen {MIDDLEGAME}")  # out of book: the bot searches
    out = await go("go depth 2")
    assert not any("book move" in line for line in out)
    assert any(line.startswith("info depth") for line in out)


# --------------------------------------------------------------------------- building
GAMES_PGN = """[Event "Rated Blitz game"]
[WhiteElo "1500"]
[BlackElo "1300"]
[TimeControl "180+0"]

1. e4 { [%clk 0:03:00] } 1... e5 { [%clk 0:03:00] } 2. Nf3 1-0

[Event "Rated Blitz game"]
[WhiteElo "1450"]
[BlackElo "1500"]
[TimeControl "300+3"]

1. e4 c5 0-1

[Event "Rated Bullet game"]
[WhiteElo "1500"]
[BlackElo "1500"]
[TimeControl "60+0"]

1. d4 d5 1/2-1/2

[Event "Rated Blitz game"]
[WhiteElo "1500"]
[BlackElo "1500"]
[TimeControl "180+0"]

1. e4 Ke7 Qh5 *

[Event "Rated Blitz game"]
[WhiteElo "1500"]
[BlackElo "1500"]
[TimeControl "180+0"]

1. e4 e5 2. Ke2 Ke7 3. Ke1 1-0

"""


async def test_build_book_replays_accepted_games(engine: EngineClient) -> None:
    after_e4 = (await engine.replay(["e4"])).plies[0].fen
    after_e5 = (await engine.replay(["e4", "e5"])).plies[1].fen
    data, stats = await build_book(
        engine, [GAMES_PGN.splitlines(keepends=True)], bands=DEFAULT_BANDS, max_ply=3, min_seconds=180, min_count=1
    )
    # Game 3 is bullet; game 4 has an illegal move (dropped whole); game 5 is cut at 3 plies.
    assert (stats.games, stats.used, stats.skipped, stats.illegal) == (5, 3, 1, 1)
    assert data.max_ply == 3
    assert data.counts == {
        (START_KEY, 1, move_code("e2e4")): 3,
        (fen_key(after_e4), 0, move_code("e7e5")): 1,
        (fen_key(after_e4), 1, move_code("e7e5")): 1,
        (fen_key(after_e4), 1, move_code("c7c5")): 1,
        (fen_key(after_e5), 1, move_code("g1f3")): 1,
        (fen_key(after_e5), 1, move_code("e1e2")): 1,
    }
    limited, stats = await build_book(engine, [GAMES_PGN.splitlines(keepends=True)], max_ply=3, max_games=2)
    assert stats.games == 2
    assert limited.counts == {}  # default min_count 5


@pytest.mark.parametrize("suffix", [".pgn", ".pgn.gz", ".pgn.zst"])
def test_cli_builds_a_book_that_the_engine_reads(tmp_path: Path, suffix: str, engine_path: Path) -> None:
    source = tmp_path / f"games{suffix}"
    raw = GAMES_PGN.encode()
    if suffix == ".pgn.gz":
        raw = gzip.compress(raw)
    elif suffix == ".pgn.zst":
        raw = zstandard.ZstdCompressor().compress(raw)
    source.write_bytes(raw)
    out = tmp_path / "book.rgbook"
    code = main(
        ["build", str(source), "-o", str(out), "--min-count", "2", "--max-ply", "4", "--engine", str(engine_path)]
    )
    assert code == 0
    data = read_book(out)
    assert data.counts == {(START_KEY, 1, move_code("e2e4")): 3}
    assert main(["info", str(out)]) == 0


def test_cli_info_rejects_a_malformed_book(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.rgbook"
    bad.write_bytes(BAD_FILES["zero count"])
    assert main(["info", str(bad)]) == 1
    assert "bad.rgbook" in capsys.readouterr().err


# --------------------------------------------------------------------------- SDK
def _profile(book: bool = True) -> BotProfile:
    return BotProfile(
        name="club", display_name="Club", description="Test", target_elo=1500, depth=2, multipv=3, book=book
    )


async def test_bot_selector_plays_from_the_book(engine_path: Path, tmp_path: Path) -> None:
    path = tmp_path / "start.rgbook"
    write_book(path, _book({(START_KEY, 1, move_code("e2e4")): 30, (START_KEY, 1, move_code("d2d4")): 10}))
    async with EngineClient(engine_path, book=path) as client:
        assert (await client.book()).loaded is True
        selector = BotSelector(_profile(), seed=5)
        decision = await selector.choose_move(client, remaining_s=300.0)
        assert decision.source == "book"
        assert decision.analysis is None
        assert decision.move in {"e2e4", "d2d4"}
        assert [(c.move, c.san, c.probability) for c in decision.candidates] == [
            ("e2e4", "e4", 0.75),
            ("d2d4", "d4", 0.25),
        ]
        assert decision.probability == (0.75 if decision.move == "e2e4" else 0.25)
        assert (decision.temperature, decision.blunder_cap, decision.complexity) == (0.0, 0.0, 0.0)

        # The move from the §5.5 stream (weights = counts), the time noise from its own stream (complexity 0,
        # opening factor 0.5).
        u = SplitMix64(5).uniform()
        assert decision.move == ("e2e4" if u * 40 < 30 else "d2d4")
        rng = random.Random(5)
        p = selector.profile.time_model
        t = p.base_seconds * 0.6 * 0.5 * rng.lognormvariate(0.0, p.variance)
        assert decision.think_time_s == pytest.approx(max(p.min_seconds, min(t, 300.0 / 20)))

        out_of_book = await selector.choose_move(client, MIDDLEGAME)
        assert out_of_book.source == "search"
        assert out_of_book.analysis is not None
        no_book = await BotSelector(_profile(book=False), seed=5).choose_move(client)
        assert no_book.source == "search"


async def test_engine_client_book_argument(engine_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundled = tmp_path / "human.rgbook"
    monkeypatch.setattr(engine_client_module, "BUNDLED_BOOK", bundled)
    async with EngineClient(engine_path) as client:  # default: the bundled book, absent here
        assert (await client.book()).loaded is False
    write_book(bundled, _book({(START_KEY, 0, move_code("e2e4")): 3}))
    async with EngineClient(engine_path) as client:
        assert (await client.book()).loaded is True
    async with EngineClient(engine_path, book=False) as client:
        assert (await client.book()).loaded is False
    with pytest.raises(EngineCommandError):
        async with EngineClient(engine_path, book=tmp_path / "missing.rgbook"):
            pass


def test_bundled_book_path_is_inside_the_package() -> None:
    assert engine_client_module.BUNDLED_BOOK.parent.name == "books"
    assert engine_client_module.BUNDLED_BOOK.parent.parent.name == "regence_sdk"
    assert engine_client_module.BUNDLED_BOOK.name == "human.rgbook"


async def test_bundled_book_is_valid_and_loaded_by_default(engine_path: Path) -> None:
    data = read_book(engine_client_module.BUNDLED_BOOK)
    assert data.bounds == DEFAULT_BANDS
    assert data.max_ply == 16
    assert len(data.counts) > 100_000
    async with EngineClient(engine_path) as client:
        for elo in [800, 1500, 1900, 2500]:
            r = await client.book(elo=elo)
            assert r.loaded is True
            assert {"e2e4", "d2d4"} <= {m.move for m in r.moves}, elo
            assert r.moves[0].move == "e2e4"
