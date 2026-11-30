"""The coach names tactics (ARCHITECTURE §7, M16): allowed and missed motifs, their texts, the summary."""

from __future__ import annotations

import pytest

from regence_sdk import CoachInterpreter, EngineClient, MoveClassification, MoveExplanation
from regence_sdk.coach_interpreter import COACH_MOTIFS
from regence_sdk.coach_texts import CoachTexts, EnglishTexts, TacticKind, UkrainianTexts
from regence_sdk.schemas import MOTIF_NAMES

DEPTH = 8
ALLOWS_FORK = "r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1"  # ...h6?? Nc7+
MISSES_FORK = "r3k3/7p/8/1N6/8/8/8/4K3 w - - 0 1"  # Ke2?? instead of Nc7+
MISSES_SKEWER = "8/8/8/8/4k1q1/8/8/R3K3 w - - 0 1"  # Kd2?? instead of Ra4+
HANGS_QUEEN = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"  # 3...Qe4+?? 4.Nxe4
BACK_RANK = "6k1/5ppp/8/8/8/8/r7/R5K1 b - - 0 1"  # ...Rb2?? Ra8+ Rb8 Rxb8#


async def _explain(engine: EngineClient, fen: str, move: str, language: str = "uk") -> MoveExplanation:
    await engine.new_game()  # analyses may depend on the hash history (GUIDE §11): start clean
    raw = await engine.analyze_move(move, fen, depth=DEPTH, multipv=3)
    return CoachInterpreter(language="en" if language == "en" else "uk").interpret(raw)


async def test_ignored_threat_comes_first_in_the_summary(engine: EngineClient) -> None:
    # Nc7+ was already threatened before ...h6: the coach says the move ignores it, and does not repeat the fork.
    e = await _explain(engine, ALLOWS_FORK, "h7h6")
    assert e.classification == MoveClassification.BLUNDER
    assert [(t.motif, t.kind, t.ply, t.san, t.squares, t.pieces) for t in e.tactics] == [
        ("fork", "threat", 1, "Nc7+", ["c7", "a8", "e8"], ["N", "r", "k"])
    ]
    assert e.tactics[0].message == "Хід не відповідає на загрозу Nc7+ (вилка)."
    assert e.summary.startswith("h6 — груба помилка: на ")
    assert e.summary.endswith("Хід не відповідає на загрозу Nc7+ (вилка).")
    # The evaluation domains stay as the supporting detail.
    assert e.insights
    assert e.insights[0].term == "material"
    en = await _explain(engine, ALLOWS_FORK, "h7h6", "en")
    assert en.tactics[0].message == "The move ignores the threat Nc7+ (a fork)."


async def test_allowed_fork_without_a_threat(engine: EngineClient) -> None:
    await engine.new_game()
    raw = await engine.analyze_move("h7h6", ALLOWS_FORK, depth=DEPTH, multipv=3)
    assert raw.threat is not None
    assert raw.threat.move == "b5c7"
    assert raw.threat.gain_cp >= 100
    e = CoachInterpreter(language="uk").interpret(raw.model_copy(update={"threat": None}))  # e.g. an engine below 1.2
    assert [(t.motif, t.kind, t.ply, t.san, t.squares, t.pieces) for t in e.tactics] == [
        ("fork", "allowed", 1, "Nc7+", ["c7", "a8", "e8"], ["N", "r", "k"])
    ]
    message = "Суперник відповідає вилкою конем: Nc7+ б’є одразу по турі на a8 і королю на e8."
    assert e.tactics[0].message == message
    assert e.summary.endswith(message)


async def test_missed_fork_and_missed_skewer(engine: EngineClient) -> None:
    fork = await _explain(engine, MISSES_FORK, "e1e2")
    assert [(t.motif, t.kind, t.ply) for t in fork.tactics] == [("fork", "missed", 0)]
    assert fork.tactics[0].message == "Була вилка конем: Nc7+ з ударом одразу по турі на a8 і королю на e8."
    skewer = await _explain(engine, MISSES_SKEWER, "e1d2")
    assert [(t.motif, t.kind) for t in skewer.tactics] == [("skewer", "missed")]
    assert skewer.tactics[0].message == (
        "Був лінійний удар Ra4+: після відходу короля з e4 можна було забрати ферзя на g4."
    )


async def test_hanging_queen_names_the_piece(engine: EngineClient) -> None:
    e = await _explain(engine, HANGS_QUEEN, "d5e4")
    assert [(t.motif, t.kind, t.squares, t.pieces) for t in e.tactics] == [("hanging_piece", "allowed", ["e4"], ["q"])]
    assert e.summary.endswith("Суперник забирає ферзя на e4 без розміну: Nxe4.")
    en = await _explain(engine, HANGS_QUEEN, "d5e4", "en")
    assert en.summary.endswith("Your opponent wins the queen on e4 for nothing: Nxe4.")


async def test_a_mate_keeps_the_mate_sentence_and_the_pattern_is_listed(engine: EngineClient) -> None:
    e = await _explain(engine, BACK_RANK, "a2b2")
    assert e.tactics[0].motif == "back_rank_mate"
    assert e.tactics[0].kind == "allowed"
    assert e.tactics[0].message == "Суперник ставить мат на останній горизонталі: Rxb8#."
    assert e.summary == "Rb2 — груба помилка. Після Rb2 суперник ставить мат у 2 ходи: Ra8+ Rb8 Rxb8#."


async def test_good_and_best_moves_have_no_tactics(engine: EngineClient) -> None:
    good = await _explain(engine, "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "e7e5")
    assert good.classification.severity < MoveClassification.INACCURACY.severity
    assert good.tactics == []
    best = await _explain(engine, MISSES_FORK, "b5c7")
    assert best.classification == MoveClassification.BEST
    assert best.tactics == []


async def test_an_engine_without_motifs_gives_no_tactics(engine: EngineClient) -> None:
    raw = await engine.analyze_move("h7h6", ALLOWS_FORK, depth=DEPTH, multipv=3)
    old = raw.model_copy(update={"motifs": None, "threat": None})  # as from an engine below protocol 1.2
    e = CoachInterpreter().interpret(old)
    assert e.tactics == []
    assert e.summary == CoachInterpreter().interpret(raw).summary.split(". ")[0] + ". " + e.insights[0].message


def test_a_mate_pattern_and_the_more_specific_check_are_named_first() -> None:
    from regence_sdk.coach_interpreter import _first
    from regence_sdk.schemas import Motif

    def motif(name: str, ply: int) -> Motif:
        return Motif.model_validate(
            {"motif": name, "ply": ply, "side": "white", "move": "e4f6", "san": "Nf6+", "squares": [], "pieces": []}
        )

    same_ply = [motif("discovered_attack", 1), motif("discovered_check", 1), motif("double_check", 1)]
    chosen = _first(same_ply, lambda m: True)
    assert chosen is not None
    assert chosen.motif == "double_check"
    chosen = _first(same_ply[:2], lambda m: True)
    assert chosen is not None
    assert chosen.motif == "discovered_check"
    chosen = _first([motif("fork", 1), motif("smothered_mate", 5)], lambda m: True)
    assert chosen is not None
    assert chosen.motif == "smothered_mate"
    chosen = _first([motif("pin", 3), motif("fork", 1)], lambda m: True)
    assert chosen is not None
    assert chosen.motif == "fork"
    # An overloaded defender is also a deflection.
    chosen = _first([motif("deflection", 1), motif("overloaded_defender", 1)], lambda m: True)
    assert chosen is not None
    assert chosen.motif == "overloaded_defender"


def test_the_coach_names_only_reliable_motifs() -> None:
    assert set(MOTIF_NAMES) >= COACH_MOTIFS
    # A mate is the mate insight, not a tactic. Removal of the defender: 60.3 % on solution lines, but only 40.1 %
    # of what the coach would name through analyze_move (20,000 puzzles), so not named (ARCHITECTURE §7, §11.4).
    assert set(MOTIF_NAMES) - COACH_MOTIFS == {"mate", "removal_of_defender"}
    assert "intermezzo" in COACH_MOTIFS  # 70.9 % as S's first move with a possible take-back
    assert "trapped_piece" in COACH_MOTIFS  # 56.9 % since the trapping move must create the attack
    assert "deflection" in COACH_MOTIFS  # 68.6 % since a check that only moves the king needs a capture
    assert "pin" in COACH_MOTIFS  # 58.6 % since the pinned-pawn rule (c)


@pytest.mark.parametrize("kind", ["allowed", "missed"])
def test_every_tactic_phrase_in_both_languages(kind: str) -> None:
    languages: list[tuple[CoachTexts, bool]] = [(UkrainianTexts(), True), (EnglishTexts(), False)]
    for texts, ukrainian in languages:
        k: TacticKind = "allowed" if kind == "allowed" else "missed"
        phrases = [
            texts.tactic_hanging(k, "Nxe4", "queen", "e4"),
            texts.tactic_fork(k, "Nc7+", "knight", [("rook", "a8"), ("king", "e8")]),
            texts.tactic_skewer(k, "Ra4+", ("king", "e4"), ("queen", "g4")),
            texts.tactic_pin(k, "Bb5", ("bishop", "b5"), ("queen", "d7")),
            texts.tactic_discovered(k, "Nf5", ("rook", "d1"), ("queen", "d8")),
            texts.tactic_discovered_check(k, "Nc5+"),
            texts.tactic_deflection(k, "Rxe4+", "knight", "h5"),
            texts.tactic_trapped(k, "Kg2", "knight", "h1"),
            texts.tactic_double_check(k, "Nf6+"),
            texts.tactic_attraction(k, "Rh8+", "h8", "king"),
            texts.tactic_back_rank_mate(k, "Ra8#"),
            texts.tactic_smothered_mate(k, "Nf7#"),
            texts.tactic_intermezzo(k, "Qa8+", "d5"),
            texts.tactic_x_ray(k, "Qxf1+", ("rook", "f8"), "f1"),
            texts.tactic_overloaded(k, "Rxe8", ("king", "f7"), "e8", "e6"),
            texts.threat_ignored("Nc7+", "fork"),
            texts.threat_ignored("Qxh7#", None),
        ]
        for text in phrases:
            assert text.endswith("."), text
            cyrillic = any("\u0400" <= c <= "\u04ff" for c in text)
            assert cyrillic == ukrainian, text
    uk = UkrainianTexts()
    # Feminine pieces take "вашу", masculine ones (the pawn too) "вашого".
    assert "вашу туру" in uk.tactic_attraction("allowed", "Bxh7", "h7", "rook")
    assert "вашого короля" in uk.tactic_attraction("allowed", "Rh8+", "h8", "king")
    assert "вашого пішака" in uk.tactic_deflection("allowed", "Rxe4+", "pawn", "h5")


def test_the_new_motif_phrases_name_pieces_and_squares() -> None:
    uk, en = UkrainianTexts(), EnglishTexts()
    assert uk.tactic_intermezzo("allowed", "Qa8+", "d5") == ("Суперник не б’є на d5 одразу: спершу проміжний хід Qa8+.")
    assert uk.tactic_x_ray("missed", "Qxf1+", ("rook", "f8"), "f1") == (
        "Був рентген Qxf1+: тура на f8 била поле f1 крізь фігуру суперника."
    )
    assert uk.tactic_overloaded("allowed", "Rxe8", ("king", "f7"), "e8", "e6") == (
        "Ваш король на f7 перевантажений: після Rxe8 він не може захищати і e8, і e6."
    )
    assert uk.tactic_overloaded("missed", "Bxe5", ("rook", "d6"), "e5", "c6") == (
        "Був перевантажений захисник: після Bxe5 тура суперника на d6 не могла захищати і e5, і c6."
    )
    assert en.tactic_x_ray("allowed", "Qxf1+", ("rook", "f8"), "f1") == (
        "Your opponent takes on f1 with an x-ray, Qxf1+: the rook on f8 hits that square through your piece."
    )
    assert en.tactic_overloaded("allowed", "Rxe8", ("king", "f7"), "e8", "e6") == (
        "Your king on f7 is overloaded: after Rxe8 it cannot guard both e8 and e6."
    )


def test_the_coach_words_each_new_motif_from_its_squares() -> None:
    from regence_sdk.schemas import Candidate, Motif

    def motif(name: str, san: str, squares: list[str], pieces: list[str]) -> Motif:
        return Motif.model_validate(
            {"motif": name, "ply": 1, "side": "black", "move": "a1a2", "san": san, "squares": squares, "pieces": pieces}
        )

    line = Candidate(
        move="f5f7",
        san="Rf7",
        score_cp=-9998,
        normalized_cp=-1000,
        depth=8,
        pv=["f5f7", "d3f1", "f7f1", "f8f1"],
        pv_san=["Rf7", "Qxf1+", "Rxf1", "Rxf1#"],
    )
    coach = CoachInterpreter(language="uk")
    cases = [
        (motif("x_ray", "Qxf1+", ["f8", "f1", "f7"], ["r", "q", "R"]), "Суперник б’є на f1 з рентгеном"),
        (motif("intermezzo", "Qa8+", ["a8", "d5"], ["Q", "R"]), "Суперник не б’є на d5 одразу"),
        (motif("overloaded_defender", "Rxe8", ["f7", "e8", "e6"], ["k", "R", "r"]), "Ваш король на f7"),
    ]
    for m, start in cases:
        message = coach._tactic(m, "allowed", line).message
        assert start in message, message
