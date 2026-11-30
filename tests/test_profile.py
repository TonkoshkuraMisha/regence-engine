"""Player profile over many games (ARCHITECTURE §7, M18): phases, tactics, domains, time, weaknesses, the command."""

from __future__ import annotations

from pathlib import Path

import pytest

from regence_sdk import EngineClient, MoveClassification
from regence_sdk.cli import main as cli_main
from regence_sdk.pgn import CoachedGame, coach_game, parse_pgn
from regence_sdk.profile import (
    bucket_of,
    clock_seconds,
    increment_seconds,
    phase_of,
    player_profile,
)
from regence_sdk.schemas import CoachingInsight, MoveExplanation, TacticInsight

GAMES = Path(__file__).parent / "data" / "fastchess_games.pgn"
# A short game with Lichess clock comments: 3+2, both sides spend different times.
CLOCK_PGN = """[Event "clock test"]
[White "Alice"]
[Black "Bob"]
[TimeControl "180+2"]
[Result "*"]

1. e4 { [%clk 0:03:00] } e5 { [%clk 0:03:00] } 2. Nf3 { [%clk 0:02:57] } Nc6 { [%clk 0:02:30] }
3. Bc4 { [%clk 0:02:50] } Nd4 { [%clk 0:01:00] } 4. Nxe5 { [%clk 0:02:51] } Qg5 { [%clk 0:00:58] } *
"""


def test_phase_of_by_move_number_and_material() -> None:
    assert phase_of("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1") == "opening"
    assert phase_of("r1bq1rk1/pp3ppp/2n5/8/8/2N5/PP3PPP/R1BQ1RK1 w - - 0 13") == "middlegame"
    # Two rooks and two bishops: 16 pawns of material, an endgame after move 12.
    assert phase_of("3r2k1/5ppp/8/2b5/8/2B5/5PPP/3R2K1 w - - 0 30") == "endgame"


def test_clocks_and_time_buckets() -> None:
    assert clock_seconds(["Good move { [%clk 0:01:05.4] }", "x"]) == pytest.approx(65.4)
    assert clock_seconds(["[%clk 1:00:00]"]) == 3600
    assert clock_seconds(["no clock"]) is None
    assert increment_seconds("180+2") == 2
    assert increment_seconds("40/7200") == 0
    assert increment_seconds(None) == 0
    assert [bucket_of(s) for s in (3.0, 10.0, 60.0, 61.0)] == ["fast", "normal", "normal", "slow"]


@pytest.fixture(scope="module")
def coached(engine_path: Path) -> list[CoachedGame]:
    import asyncio

    async def run() -> list[CoachedGame]:
        async with EngineClient(engine_path, hash_mb=16, book=False) as client:
            return [await coach_game(client, g, depth=4) for g in parse_pgn(GAMES.read_text(encoding="utf-8"))]

    return asyncio.run(run())


def test_profile_of_one_player(coached: list[CoachedGame]) -> None:
    dev = player_profile(coached, "  DEV ", language="uk")  # case and blanks ignored
    both = player_profile(coached)
    assert dev.games == 4
    assert both.games == 4
    assert both.moves == sum(len(g.explanations) for g in coached)
    assert 0 < dev.moves < both.moves
    assert sum(dev.counts.values()) == dev.moves
    errors = (MoveClassification.INACCURACY, MoveClassification.MISTAKE, MoveClassification.BLUNDER)
    assert dev.errors == sum(dev.counts[c] for c in errors)
    assert sum(t.moves for t in dev.phases.values()) == dev.moves
    assert dev.time is None  # fastchess writes no [%clk]
    assert dev.summary[0].startswith("Профіль гравця   DEV : 4 партії")
    assert all(w.errors >= 2 for w in dev.weaknesses)
    assert player_profile(coached, "nobody").games == 0
    en = player_profile(coached, "dev", language="en")
    assert en.summary[0].startswith("Profile of dev: 4 games")
    assert en.model_dump(exclude={"summary", "weaknesses", "language", "player"}) == dev.model_dump(
        exclude={"summary", "weaknesses", "language", "player"}
    )


def test_weaknesses_rank_by_errors_then_loss(coached: list[CoachedGame]) -> None:
    base = coached[0]
    e = base.explanations[0]
    fork = TacticInsight(
        motif="fork", kind="threat", ply=1, move="b5c7", san="Nc7+", squares=[], pieces=[], message="x"
    )
    fork_allowed = fork.model_copy(update={"kind": "allowed"})
    pin_missed = fork.model_copy(update={"motif": "pin", "kind": "missed"})
    material = CoachingInsight(term="material", category="tactical", impact_cp=-300, message="x")
    king = CoachingInsight(term="king_safety", category="positional", impact_cp=-90, message="x")

    def err(loss: float, tactics: list[TacticInsight], first: CoachingInsight) -> MoveExplanation:
        return e.model_copy(
            update={
                "classification": MoveClassification.MISTAKE,
                "win_prob_loss": loss,
                "tactics": tactics,
                "insights": [first],
            }
        )

    explanations = (
        err(25.0, [fork, fork_allowed], material),  # the fork counts once for this error
        err(22.0, [fork], material),
        err(21.0, [pin_missed], king),
        err(40.0, [pin_missed], king),
        err(12.0, [], king),
        e.model_copy(update={"classification": MoveClassification.GOOD, "tactics": [fork]}),  # not an error
    )
    game = CoachedGame(game=base.game, plies=tuple(range(len(explanations))), explanations=explanations)
    profile = player_profile([game], language="uk")
    assert profile.allowed == {"fork": 2}
    assert profile.missed == {"pin": 2}
    assert profile.domains == {"material": 2, "king_safety": 3}
    assert [(w.kind, w.name, w.errors) for w in profile.weaknesses] == [
        ("domain", "king_safety", 3),
        ("missed", "pin", 2),  # 61 points of ΔW against the fork's 47 and material's 47
        ("allowed", "fork", 2),
    ]
    assert profile.weaknesses[0].message == "Слабке місце — безпека короля: 3 помилки."
    assert profile.weaknesses[1].message == "Ви часто пропускаєте зв’язки: 2 помилки."
    assert profile.weaknesses[2].message == "Ви часто допускаєте вилки: 2 помилки."
    en = player_profile([game], language="en")
    assert en.weaknesses[2].message == "You often allow forks: 2 errors."
    # A cause that occurs once is not a weakness.
    single = CoachedGame(game=base.game, plies=(0,), explanations=(explanations[0],))
    one = player_profile([single], language="uk")
    assert one.errors == 1
    assert one.weaknesses == []
    assert one.summary[-1] == "Повторюваних слабкостей не видно (жодна причина не трапилася двічі)."


def test_time_buckets_from_lichess_clocks(engine_path: Path) -> None:
    import asyncio

    game = parse_pgn(CLOCK_PGN)[0]

    async def run() -> CoachedGame:
        async with EngineClient(engine_path, hash_mb=16, book=False) as client:
            return await coach_game(client, game, depth=3)

    profile = player_profile([asyncio.run(run())], "Bob", language="uk")
    assert profile.moves == 4
    # Bob: e5 has no previous clock; Nc6 30 s + 2 = 32 s, Nd4 90 + 2 = 92 s, Qg5 2 + 2 = 4 s.
    assert profile.time is not None
    assert {b: t.moves for b, t in profile.time.items()} == {"fast": 1, "normal": 1, "slow": 1}
    assert any(line.startswith("Довгі ходи (понад 60 с): ") for line in profile.summary)


def test_profile_command(engine_path: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    pgn = tmp_path / "clock.pgn"
    pgn.write_text(CLOCK_PGN, encoding="utf-8")
    args = ["profile", str(pgn), "--player", "alice", "--depth", "3", "--engine", str(engine_path)]
    assert cli_main(args) == 0
    out = capsys.readouterr().out
    assert out.startswith("Profile of alice: 1 game, 4 moves")  # English by default
    assert cli_main([*args[:3], "carol", *args[4:]]) == 3
    assert "no game of carol" in capsys.readouterr().err
    bad = tmp_path / "bad.pgn"
    bad.write_text("1. e4 e5 2. Qh5 {", encoding="utf-8")
    assert cli_main(["profile", str(bad)]) == 1
    assert cli_main([*args, "--lang", "uk"]) == 0
    assert capsys.readouterr().out.startswith("Профіль гравця alice: 1 партія, 4 ходи")
