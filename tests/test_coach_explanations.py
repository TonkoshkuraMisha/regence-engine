"""Milestone 5: coach interpreter — classification, root causes and English (and Ukrainian) explanations on real
positions."""

from __future__ import annotations

import inspect
import re

import pytest

from regence_sdk import EngineClient
from regence_sdk.coach_interpreter import (
    CoachInterpreter,
    classify_move,
    format_pawns_uk,
    join_uk,
    uk_plural,
    win_probability,
)
from regence_sdk.coach_texts import (
    CLASSIFICATION_UK,
    LANGUAGES,
    CoachTexts,
    EnglishTexts,
    UkrainianTexts,
    coach_texts,
    en_count,
    en_plural,
    format_pawns_en,
    join_en,
)
from regence_sdk.schemas import Candidate, MoveClassification, MoveExplanation

SCANDINAVIAN = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"  # after 1.e4 d5 2.exd5 Qxd5 3.Nc3
SCHOLAR = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"  # 4.Qxf7# is on the board
BACK_RANK = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
# Positional fixtures: each motif dominates the played-vs-best leaf difference at every depth from 7 to 10,
# and at depth 8 also with the M9 history heuristics, so the expected explanation does not hinge on the
# shape of one particular search tree.
QUIET_MIDDLEGAME = "r2q1rk1/pp1nbppp/2p1p3/3pPb2/3P4/2P2N2/PP2BPPP/R1BQ1RK1 w - - 0 9"  # 9.Bd3 is best at depths 6-12
# Black has just taken a knight on c3: 1.Bxc3 keeps the queenside pawns together, 1.bxc3 isolates a2 and c3.
RECAPTURE_CHOICE = "6k1/pp3ppp/4pn2/8/8/2b1PN2/PP1B1PPP/6K1 w - - 0 1"
# Queen and bishop battery on the long diagonal: 1.g4? strips the king (1...Nxg4 2.f3 Qh4 with a lasting attack).
LONG_DIAGONAL = "r4rk1/pb2qppp/1p2pn2/2p5/2PP4/P1QBP3/5PPP/R4RK1 w - - 0 15"

DEPTH = 8


# --------------------------------------------------------------------------- pure helpers
def test_win_probability_model() -> None:
    assert win_probability(0) == pytest.approx(50.0)
    for cp in (35, 120, 400, 1500):
        assert win_probability(cp) + win_probability(-cp) == pytest.approx(100.0)
        assert win_probability(cp) > win_probability(cp - 10)
    assert win_probability(2000) > 99.9


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (1, "хід"),
        (2, "ходи"),
        (4, "ходи"),
        (5, "ходів"),
        (11, "ходів"),
        (12, "ходів"),
        (21, "хід"),
        (22, "ходи"),
        (25, "ходів"),
        (101, "хід"),
        (111, "ходів"),
        (0, "ходів"),
    ],
)
def test_ukrainian_plural(n: int, expected: str) -> None:
    assert uk_plural(n, ("хід", "ходи", "ходів")) == expected


def test_ukrainian_formatting_helpers() -> None:
    assert format_pawns_uk(812) == "8,1 пішака"
    assert format_pawns_uk(35) == "0,3 пішака"
    assert join_uk(["ферзя"]) == "ферзя"
    assert join_uk(["ферзя", "коня"]) == "ферзя і коня"
    assert join_uk(["ферзя", "коня", "2 пішаки"]) == "ферзя, коня і 2 пішаки"


def _cand(normalized: int, mate: int | None = None) -> Candidate:
    score = normalized if mate is None else (10000 - mate if mate > 0 else -10000 - mate)
    return Candidate(
        move="e2e4", san="e4", score_cp=score, mate=mate, normalized_cp=normalized, depth=8, pv=["e2e4"], pv_san=["e4"]
    )


def _played_for_loss(best_cp: int, wp_loss: float) -> int:
    """Smallest played score (cp) whose expected-score loss vs ``best_cp`` is at most ``wp_loss``."""
    target = win_probability(best_cp) - wp_loss
    lo, hi = -3000, best_cp
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if win_probability(mid) >= target:
            hi = mid
        else:
            lo = mid
    return hi


@pytest.mark.parametrize(
    ("wp_loss", "expected"),
    [
        (1.0, MoveClassification.EXCELLENT),
        (3.0, MoveClassification.GOOD),
        (7.0, MoveClassification.GOOD),  # 5..10 is folded into "good" (ARCHITECTURE §7)
        (12.0, MoveClassification.INACCURACY),
        (22.0, MoveClassification.MISTAKE),
        (35.0, MoveClassification.BLUNDER),
    ],
)
def test_classification_bands(wp_loss: float, expected: MoveClassification) -> None:
    played_cp = _played_for_loss(0, wp_loss)
    cls, loss = classify_move(is_best=False, delta_cp=-played_cp, best=_cand(0), played=_cand(played_cp))
    assert loss == pytest.approx(wp_loss, abs=0.2)
    assert cls == expected


def test_best_move_and_zero_delta_are_best() -> None:
    assert classify_move(is_best=True, delta_cp=0, best=_cand(30), played=_cand(30))[0] == MoveClassification.BEST
    assert classify_move(is_best=False, delta_cp=0, best=_cand(30), played=_cand(30))[0] == MoveClassification.BEST


def test_centipawn_floor_makes_large_losses_at_least_mistakes() -> None:
    # +1500 -> +1250 barely changes the expected score, but 250 cp is still a mistake.
    cls, loss = classify_move(is_best=False, delta_cp=250, best=_cand(1500), played=_cand(1250))
    assert loss < 2.0
    assert cls == MoveClassification.MISTAKE


def test_mate_overrides() -> None:
    allows_mate = classify_move(is_best=False, delta_cp=2100, best=_cand(100), played=_cand(-1998, mate=-2))
    assert allows_mate[0] == MoveClassification.BLUNDER
    missed_mate_level = classify_move(is_best=False, delta_cp=1999, best=_cand(1999, mate=1), played=_cand(0))
    assert missed_mate_level[0] == MoveClassification.BLUNDER
    missed_mate_winning = classify_move(is_best=False, delta_cp=1399, best=_cand(1999, mate=1), played=_cand(600))
    assert missed_mate_winning[0] == MoveClassification.MISTAKE
    slower_mate = classify_move(is_best=False, delta_cp=2, best=_cand(1999, mate=1), played=_cand(1997, mate=3))
    assert slower_mate[0] == MoveClassification.EXCELLENT


# --------------------------------------------------------------------------- Ukrainian text
_CYRILLIC = re.compile(r"[а-яєіїґ]", re.IGNORECASE)


_SQUARE = re.compile(r"\b[a-h][1-8]\b")


def _assert_ukrainian(text: str, sans: list[str]) -> None:
    """Ukrainian prose: Cyrillic present, and no Latin letters outside move notation and squares (e4)."""
    assert _CYRILLIC.search(text), text
    stripped = text
    for san in sorted(set(sans), key=len, reverse=True):
        stripped = stripped.replace(san, "")
    stripped = _SQUARE.sub("", stripped)
    assert not re.search(r"[A-Za-z]", stripped), (text, stripped)


def _assert_all_ukrainian(e: MoveExplanation) -> None:
    sans = [*e.best_line_san, *e.played_line_san, e.best_san, e.played_san, *(t.san for t in e.tactics)]
    _assert_ukrainian(e.summary, sans)
    for insight in e.insights:
        _assert_ukrainian(insight.message, sans)
    for tactic in e.tactics:
        _assert_ukrainian(tactic.message, sans)


async def _explain(engine: EngineClient, fen: str, move: str) -> MoveExplanation:
    raw = await engine.analyze_move(move, fen, depth=DEPTH, multipv=3)
    e = CoachInterpreter(language="uk").interpret(raw)
    # The verdict is a faithful view of the engine data.
    assert e.term_deltas == raw.delta_trace.terms
    assert e.delta_cp == raw.delta_cp
    assert e.best_move == raw.best.move
    assert e.played_move == move
    assert e.best_line_san == raw.best.pv_san
    _assert_all_ukrainian(e)
    return e


# --------------------------------------------------------------------------- real positions
async def test_blunder_hanging_queen(engine: EngineClient) -> None:
    # 3...Qe4+?? 4.Nxe4: the queen is simply lost.
    e = await _explain(engine, SCANDINAVIAN, "d5e4")
    assert e.classification == MoveClassification.BLUNDER
    assert e.motif == "tactical"
    assert e.delta_cp >= 700
    assert e.insights[0].term == "material"
    assert e.insights[0].category == "tactical"
    assert "втрачаєте ферзя" in e.insights[0].message
    assert e.summary.startswith("Qe4+ — груба помилка: на ")
    assert "ферзя" in e.summary
    assert e.best_san in e.summary


async def test_missed_mate_in_one(engine: EngineClient) -> None:
    # 4.d3?? misses Qxf7# (and leaves the queen en prise to ...Nxh5).
    e = await _explain(engine, SCHOLAR, "d2d3")
    assert e.classification == MoveClassification.BLUNDER
    assert e.best_san == "Qxf7#"
    assert e.best_mate == 1
    assert e.motif == "tactical"
    assert e.insights[0].term == "mate"
    assert "Ви пропустили форсований мат у 1 хід: Qxf7#" in e.insights[0].message
    assert e.summary == f"d3 — груба помилка. {e.insights[0].message}"


async def test_missed_mate_while_winning_is_a_mistake(engine: EngineClient) -> None:
    e = await _explain(engine, BACK_RANK, "h2h3")
    assert e.classification == MoveClassification.MISTAKE  # still a rook up, but Rd8# was mate
    assert "мат у 1 хід: Rd8#" in e.summary


async def test_best_move_mate(engine: EngineClient) -> None:
    e = await _explain(engine, SCHOLAR, "h5f7")
    assert e.classification == MoveClassification.BEST
    assert e.motif == "none"
    assert e.insights == []
    assert e.delta_cp == 0
    assert e.win_prob_loss == 0.0
    assert e.summary == "Qxf7# — найкращий хід: він веде до мату в 1 хід."


async def test_best_quiet_move(engine: EngineClient) -> None:
    raw = await engine.analyze_move("e2d3", QUIET_MIDDLEGAME, depth=DEPTH, multipv=3)
    assert raw.is_best  # Bd3 is the engine's choice at this depth
    e = CoachInterpreter(language="uk").interpret(raw)
    assert e.classification == MoveClassification.BEST
    assert e.summary == "Bd3 — найкращий хід."


async def test_positional_mistake_pawn_structure(engine: EngineClient) -> None:
    # 1.bxc3 wins the same material as 1.Bxc3 but leaves White with isolated a- and c-pawns.
    e = await _explain(engine, RECAPTURE_CHOICE, "b2c3")
    assert e.classification != MoveClassification.BEST
    assert e.motif == "positional"
    assert e.insights[0].term == "pawn_structure"
    assert e.insights[0].category == "positional"
    assert e.insights[0].message == "bxc3 створює у вашому таборі ізольованого пішака."
    assert e.summary.startswith(f"bxc3 — {CLASSIFICATION_UK[e.classification]}: на ")
    assert "слабше, ніж Bxc3" in e.summary


async def test_positional_mistake_king_shelter(engine: EngineClient) -> None:
    # 1.g4? opens the castled king to the queen and bishop battery on the long diagonal.
    e = await _explain(engine, LONG_DIAGONAL, "g2g4")
    assert e.classification != MoveClassification.BEST
    assert e.motif == "positional"
    assert e.term_deltas["king_safety"] < 0
    assert e.insights[0].term == "king_safety"
    assert e.insights[0].message == "g4 послаблює пішакове прикриття вашого короля."
    assert "послаблює пішакове прикриття вашого короля" in e.summary


async def test_root_causes_are_ranked_by_loss(engine: EngineClient) -> None:
    e = await _explain(engine, SCANDINAVIAN, "d5e4")
    term_insights = [i for i in e.insights if i.term != "mate"]
    assert 1 <= len(term_insights) <= 3
    impacts = [i.impact_cp for i in term_insights]
    assert impacts == sorted(impacts)
    assert all(i.impact_cp <= -15 for i in term_insights)
    assert all(i.term != "tempo" for i in term_insights)
    assert all(i.impact_cp == e.term_deltas[i.term] for i in term_insights)


async def test_excellent_moves_get_no_causes(engine: EngineClient) -> None:
    """TODOME 7 (a): a move within 2 points of expected score of the best is not nit-picked; a good one still is."""
    await engine.new_game()
    raw = await engine.analyze_move("d5e4", SCANDINAVIAN, depth=8, multipv=3)
    assert any(v <= -15 for v in raw.delta_trace.terms.values())  # the domains would give causes
    best = raw.best.model_copy(update={"normalized_cp": 30, "score_cp": 30, "mate": None})

    def scored(cp: int) -> MoveExplanation:
        played = raw.played.model_copy(update={"normalized_cp": cp, "score_cp": cp, "mate": None})
        changed = raw.model_copy(update={"best": best, "played": played, "delta_cp": 30 - cp})
        return CoachInterpreter(language="uk").interpret(changed)

    excellent = scored(25)
    assert excellent.classification == MoveClassification.EXCELLENT
    assert excellent.insights == []
    assert excellent.tactics == []
    assert excellent.summary == f"{raw.played.san} — чудовий хід: на {format_pawns_uk(5)} слабше, ніж {raw.best.san}."
    good = scored(-20)
    assert good.classification == MoveClassification.GOOD
    assert good.insights
    assert good.summary.endswith(good.insights[0].message)


async def test_explain_move_convenience(engine: EngineClient) -> None:
    e = await CoachInterpreter().explain_move(engine, "d5e4", SCANDINAVIAN, depth=6)
    assert e.classification == MoveClassification.BLUNDER
    assert e.depth >= 1


# --------------------------------------------------------------------------- English
def test_english_formatting_helpers() -> None:
    assert en_plural(1, ("move", "moves")) == "move"
    assert en_plural(2, ("move", "moves")) == "moves"
    assert en_count(1, ("queen", "queens")) == "a queen"
    assert en_count(3, ("pawn", "pawns")) == "3 pawns"
    assert join_en(["a queen"]) == "a queen"
    assert join_en(["a queen", "a knight", "2 pawns"]) == "a queen, a knight and 2 pawns"
    assert format_pawns_en(812) == "8.1 pawns"
    assert format_pawns_en(100) == "1.0 pawn"
    assert format_pawns_en(35) == "0.3 pawns"


def test_english_is_the_default_language() -> None:
    assert LANGUAGES == ("en", "uk")
    assert CoachInterpreter().language == "en"
    assert isinstance(CoachInterpreter().texts, EnglishTexts)


def test_unknown_language_is_rejected() -> None:
    with pytest.raises(ValueError, match="language"):
        coach_texts("de")  # type: ignore[arg-type]  # deliberately outside the Literal
    with pytest.raises(ValueError, match="language"):
        CoachInterpreter(language="de")  # type: ignore[arg-type]  # deliberately outside the Literal


_SAMPLE_ARGS: dict[str, object] = {
    "b": "Bxc3",
    "move": "e2e5",
    "result": "1-0",
    "share": 45,
    "band": 2200,
    "same": False,
    "p": "bxc3",
    "n": 2,
    "pawns": 3,
    "squares": 4,
    "attackers": 2,
    "line": ["Qxf7#"],
    "given": {"queens": 1, "pawns": 2},
    "got": {"rooks": 1},
    "lost": {"knights": 2},
    "weakness": "isolated_pawns",
    "cls": MoveClassification.MISTAKE,
    "delta_cp": 120,
    "side": "white",
    "accuracy": 87,
    "errors": {MoveClassification.BLUNDER: 1, MoveClassification.INACCURACY: 2},
    "kind": "allowed",
    "san": "Nc7+",
    "piece": "knight",
    "square": "e4",
    "targets": [("rook", "a8"), ("king", "e8")],
    "front": ("king", "e4"),
    "back": ("queen", "g4"),
    "source": ("rook", "d1"),
    "target": ("queen", "d8"),
    "lured": "king",
    "motif": "fork",
    "pinner": ("bishop", "b5"),
    "pinned": ("queen", "d7"),
    "defender": "knight",
    "guard": ("king", "f7"),
    "slider": ("rook", "f8"),
    "first": "e8",
    "second": "e6",
    "player": "MyNick",
    "games": 3,
    "moves": 120,
    "acpl": 34,
    "counts": {MoveClassification.BLUNDER: 1, MoveClassification.MISTAKE: 2},
    "phase": "middlegame",
    "bucket": "fast",
    "errors_count": 4,
    "name": "fork",
    "count": 3,
    "played": "cursed_win",
    "was_won": True,
    "wdl": "blessed_loss",
}
_PHRASES = sorted(name for name in vars(CoachTexts) if not name.startswith("_") and callable(vars(CoachTexts)[name]))


@pytest.mark.parametrize("name", _PHRASES)
def test_every_phrase_exists_in_both_languages(name: str) -> None:
    uk, en = getattr(UkrainianTexts(), name), getattr(EnglishTexts(), name)
    params = list(inspect.signature(getattr(CoachTexts, name)).parameters)[1:]
    assert list(inspect.signature(uk).parameters) == params
    assert list(inspect.signature(en).parameters) == params
    args = [_SAMPLE_ARGS[p] for p in params]
    uk_text, en_text = uk(*args), en(*args)
    assert _CYRILLIC.search(uk_text), uk_text
    assert not _CYRILLIC.search(en_text), en_text
    assert en_text[0].isupper() or en_text[0] in "abcdefghKQRBNO", en_text  # sentences may start with a move
    assert en_text.endswith(".") or name in ("side_name", "profile_weaknesses_title"), en_text  # headings


def test_english_phrases_name_counts_and_moves() -> None:
    en = EnglishTexts()
    assert en.material_bad_trade("Bxc3", "bxc3", {"queens": 1, "pawns": 2}, {"rooks": 1}, 6) == (
        "bxc3 leads to a bad trade: you give a queen and 2 pawns for a rook, about 6 pawns less in total than "
        "after Bxc3."
    )
    assert en.missed_mate(1, ["Qxf7#"]) == "You missed a forced mate in 1 move: Qxf7#."
    assert en.allows_mate("h3", 2, ["Qh2+", "Kf1", "Qh1#"]) == "After h3 your opponent mates in 2 moves: Qh2+ Kf1 Qh1#."
    assert (
        en.summary_head("Nf3", MoveClassification.INACCURACY, 45, "e4")
        == "Nf3 is an inaccuracy: 0.5 pawns worse than e4."
    )
    assert en.report_side("black", 91, {}) == "Black: accuracy 91%, no mistakes."
    assert en.report_side("white", 70, {MoveClassification.MISTAKE: 1, MoveClassification.INACCURACY: 3}) == (
        "White: accuracy 70%, 1 mistake, 3 inaccuracies."
    )


def _assert_english(e: MoveExplanation) -> None:
    for text in [e.summary, *(i.message for i in e.insights), *(t.message for t in e.tactics)]:
        assert not _CYRILLIC.search(text), text


async def test_english_explanations_on_real_positions(engine: EngineClient) -> None:
    async def explain(fen: str, move: str) -> MoveExplanation:
        raw = await engine.analyze_move(move, fen, depth=DEPTH, multipv=3)
        uk, en = CoachInterpreter(language="uk").interpret(raw), CoachInterpreter().interpret(raw)
        # The language changes only the words: verdict, motif and root causes are the same.
        words = {"summary", "insights", "tactics"}
        assert en.model_dump(exclude=words) == uk.model_dump(exclude=words)
        assert [(i.term, i.category, i.impact_cp) for i in en.insights] == [
            (i.term, i.category, i.impact_cp) for i in uk.insights
        ]
        assert [t.model_dump(exclude={"message"}) for t in en.tactics] == [
            t.model_dump(exclude={"message"}) for t in uk.tactics
        ]
        _assert_english(en)
        return en

    queen = await explain(SCANDINAVIAN, "d5e4")
    assert "you lose a queen" in queen.insights[0].message
    assert queen.summary.startswith("Qe4+ is a blunder: ")
    mate = await explain(SCHOLAR, "d2d3")
    assert mate.insights[0].message == "You missed a forced mate in 1 move: Qxf7#."
    assert mate.summary == f"d3 is a blunder. {mate.insights[0].message}"
    best = await explain(SCHOLAR, "h5f7")
    assert best.summary == "Qxf7# is the best move: it mates in 1 move."
    pawns = await explain(RECAPTURE_CHOICE, "b2c3")
    assert pawns.insights[0].message == "bxc3 creates an isolated pawn in your camp."
    assert "worse than Bxc3" in pawns.summary
    king = await explain(LONG_DIAGONAL, "g2g4")
    assert king.insights[0].message == "g4 weakens the pawn shield of your king."


async def test_english_has_no_cyrillic_on_many_moves(engine: EngineClient) -> None:
    """Every legal move of a few positions, so that most explanation branches are exercised."""
    coach_en = CoachInterpreter(language="en")
    for fen in [SCANDINAVIAN, RECAPTURE_CHOICE, LONG_DIAGONAL, BACK_RANK]:
        moves = (await engine.perft(1, fen, divide=True)).moves
        assert moves is not None
        for move in sorted(moves)[:12]:
            raw = await engine.analyze_move(move, fen, depth=4, multipv=2)
            _assert_english(coach_en.interpret(raw))
