"""tools.coachbench: coaching quality metrics on the golden set (ARCHITECTURE §11)."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest
import zstandard

from regence_sdk import EngineClient
from regence_sdk.schemas import MoveClassification
from tools import coachbench as cb

ROOT = Path(__file__).resolve().parent.parent
# Changing the golden set is a deliberate act (§11.1): rebuild it, re-measure the baseline, update this pin.
GOLDEN_SHA256 = "69fa0d75c5f5ed59cadd39b56303e49e85cf225953df55a18006f7b066e55c68"

SCANDINAVIAN = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"
QUIET_MIDDLEGAME = "r2q1rk1/pp1nbppp/2p1p3/3pPb2/3P4/2P2N2/PP2BPPP/R1BQ1RK1 w - - 0 9"
RECAPTURE_CHOICE = "6k1/pp3ppp/4pn2/8/8/2b1PN2/PP1B1PPP/6K1 w - - 0 1"


# --------------------------------------------------------------------------- verdicts and causes
@pytest.mark.parametrize(
    ("cls", "verdict"),
    [
        (MoveClassification.BEST, "good"),
        (MoveClassification.EXCELLENT, "good"),
        (MoveClassification.GOOD, "good"),
        (MoveClassification.INACCURACY, "inaccuracy"),
        (MoveClassification.MISTAKE, "mistake"),
        (MoveClassification.BLUNDER, "blunder"),
    ],
)
def test_verdict_groups(cls: MoveClassification, verdict: str) -> None:
    assert cb.verdict_of(cls) == verdict


async def test_main_cause_of_real_explanations(engine: EngineClient) -> None:
    queen = await cb.explain(engine, SCANDINAVIAN, "d5e4", 8)
    assert cb.main_cause(queen) == "material"
    r = cb.depth_result(queen)
    assert (r.verdict, r.cause, r.mate) == ("blunder", "material", False)
    assert r.cause_cp == queen.term_deltas["material"]
    assert r.delta_cp == queen.delta_cp
    best = await cb.explain(engine, QUIET_MIDDLEGAME, "e2d3", 8)
    assert cb.main_cause(best) == "none"
    assert cb.depth_result(best).cause_cp is None


async def test_explain_does_not_depend_on_earlier_commands(engine: EngineClient) -> None:
    first = await cb.explain(engine, RECAPTURE_CHOICE, "b2c3", 8)
    await engine.analyze_move("d5e4", SCANDINAVIAN, depth=9, multipv=3)
    again = await cb.explain(engine, RECAPTURE_CHOICE, "b2c3", 8)
    assert again == first


def _r(
    verdict: str, cause: str = "none", delta: int = 100, cause_cp: int | None = None, mate: bool = False
) -> cb.DepthResult:
    classification = {"good": "good", "inaccuracy": "inaccuracy", "mistake": "mistake", "blunder": "blunder"}[verdict]
    return cb.DepthResult(
        classification=MoveClassification(classification),
        verdict=verdict,  # type: ignore[arg-type]  # the test passes valid literals
        cause=cause,
        delta_cp=delta,
        cause_cp=cause_cp,
        mate=mate,
    )


def test_faithfulness_rule() -> None:
    assert cb.faithful(_r("mistake", "king_safety", 100, -50)) is True
    assert cb.faithful(_r("mistake", "king_safety", 100, -49)) is False
    assert cb.faithful(_r("mistake", "king_safety", 100, 20)) is False
    assert cb.faithful(_r("good")) is None
    assert cb.faithful(_r("blunder", "mate", 900, None, mate=True)) is None
    assert cb.faithful(_r("blunder", "material", 900, -900, mate=True)) is None
    assert cb.faithful(_r("inaccuracy", "none", 80)) is None


def _golden(refs: list[str]) -> cb.GoldenSet:
    positions = [
        cb.GoldenPosition(
            id=f"p{i}",
            source="fixture",
            fen=SCANDINAVIAN,
            move="d5e4",
            themes=[],
            rating=None,
            reference=cb.Reference(
                depth=20,
                classification=MoveClassification.MISTAKE,
                verdict=v,  # type: ignore[arg-type]  # the test passes valid literals
                cause="material",
                motif="tactical",
                delta_cp=0,
                best_move="d5a5",
            ),
        )
        for i, v in enumerate(refs)
    ]
    return cb.GoldenSet(version=1, created="2026-11-24", engine="x", sources={}, positions=positions)


def _per(*rows: tuple[cb.DepthResult, cb.DepthResult, cb.DepthResult]) -> dict[str, dict[str, cb.DepthResult]]:
    """Results per position at the three depths of cb.DEPTHS; the first is the coach's depth."""
    assert cb.DEPTHS[0] == cb.COACH_DEPTH
    return {f"p{i}": dict(zip(map(str, cb.DEPTHS), row, strict=True)) for i, row in enumerate(rows)}


def test_metrics_on_known_results() -> None:
    golden = _golden(["mistake", "blunder", "good", "inaccuracy"])
    m1 = _r("mistake", "king_safety", 100, -80)
    per = _per(
        (m1, m1, m1),  # stable, faithful, agrees
        (_r("blunder", "material", 500, -100), _r("blunder", "material", 500, -100), _r("blunder", "threats")),
        (_r("good"), _r("good"), _r("good", "none", 5)),  # stable (delta does not count), agrees
        (_r("mistake", "mobility", 90, -60), _r("mistake", "mobility"), _r("inaccuracy", "mobility", 60, -10)),
    )
    m = cb.compute_metrics(golden, per)
    assert m.positions == 4
    assert m.stability == 50.0  # p0 and p2
    assert m.agreement == 75.0  # p3 says mistake at the coach's depth, the reference inaccuracy
    assert m.faithfulness_positions == 3  # p0, p1, p3 at the coach's depth
    assert m.faithfulness == pytest.approx(66.7)  # p1: 100 of 500 is not half
    assert cb.explain_line(m) == "Explain: stability 50.0 %, faithfulness 66.7 %, agreement 75.0 % (4 positions)"


def _results(
    stability: float,
    faithfulness: float,
    agreement: float,
    sha: str = "s",
    per: dict[str, dict[str, cb.DepthResult]] | None = None,
) -> cb.Results:
    return cb.Results(
        golden_sha256=sha,
        depths=list(cb.DEPTHS),
        coach_depth=cb.COACH_DEPTH,
        multipv=3,
        hash_mb=16,
        engine="x",
        metrics=cb.Metrics(
            stability=stability, faithfulness=faithfulness, agreement=agreement, positions=1, faithfulness_positions=1
        ),
        positions=per or {},
    )


def test_gate_tolerance_and_stale_baseline() -> None:
    base = _results(80.0, 70.0, 60.0)
    assert cb.check(_results(78.0, 68.0, 58.0), base) == []
    problems = cb.check(_results(77.9, 70.0, 61.0), base)
    assert len(problems) == 1
    assert problems[0].startswith("stability 77.9 %")
    assert len(cb.check(_results(0.0, 0.0, 0.0), base)) == 3
    assert "golden set differs" in cb.check(_results(90.0, 90.0, 90.0, sha="t"), base)[0]


def test_compare_two_builds() -> None:
    a = _results(
        0, 0, 0, per=_per((_r("good"), _r("good"), _r("good")), (_r("mistake", "mobility"), _r("mistake"), _r("good")))
    )
    b = _results(
        0,
        0,
        0,
        per=_per((_r("good"), _r("good"), _r("blunder")), (_r("mistake", "threats"), _r("mistake"), _r("good"))),
    )
    assert cb.changed_positions(a, b) == ["p1"]  # the coach's depth only
    assert cb.agreement_between(a, b) == 50.0


# --------------------------------------------------------------------------- puzzle sampling
def _row(pid: str, themes: str, rating: int = 1500, popularity: int = 90, plays: int = 500) -> dict[str, str]:
    return {
        "PuzzleId": pid,
        "FEN": SCANDINAVIAN,
        "Moves": "d5e4 c3e4",
        "Rating": str(rating),
        "RatingDeviation": "75",
        "Popularity": str(popularity),
        "NbPlays": str(plays),
        "Themes": themes,
        "GameUrl": "https://lichess.org/x",
        "OpeningTags": "",
        "DailyDate": "",
    }


def test_select_puzzles_filters_and_balances_themes() -> None:
    rows = [
        _row("a", "fork pin"),  # both empty: fork comes first in the list
        _row("b", "fork pin"),  # fork has 1, pin 0 -> pin
        _row("c", "fork", rating=700),  # too easy
        _row("d", "fork", rating=2500),  # too hard
        _row("e", "fork", popularity=40),
        _row("f", "fork", plays=99),
        _row("g", "crushing long"),  # no listed theme
        _row("h", "pin"),  # pin is full
        _row("i", "fork"),  # fills fork: every quota is full, stop
        _row("j", "fork"),
    ]
    picked = cb.select_puzzles(rows, themes=("fork", "pin"), per_theme=2)
    assert [(p.id, t) for p, t in picked] == [("a", "fork"), ("b", "pin"), ("h", "pin"), ("i", "fork")]
    assert picked[0][0].move == "d5e4"  # the move that allowed the tactic, not the solution
    assert picked[0][0].themes == ("fork", "pin")


def test_open_puzzles_reads_a_zstd_csv(tmp_path: Path) -> None:
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(_row("a", "fork")))
    writer.writeheader()
    writer.writerow(_row("a", "fork"))
    path = tmp_path / "puzzles.csv.zst"
    path.write_bytes(zstandard.ZstdCompressor().compress(text.getvalue().encode("utf-8")))
    with cb.open_puzzles(str(path)) as (rows, modified):
        assert [r["PuzzleId"] for r in rows] == ["a"]
        assert modified.startswith("20")


# --------------------------------------------------------------------------- engine runs
async def test_results_do_not_depend_on_the_number_of_engines(engine_path: Path) -> None:
    golden = _golden(["blunder", "good", "mistake"])
    golden = golden.model_copy(
        update={
            "positions": [
                p.model_copy(update={"fen": fen, "move": move})
                for p, (fen, move) in zip(
                    golden.positions,
                    [(SCANDINAVIAN, "d5e4"), (QUIET_MIDDLEGAME, "e2d3"), (RECAPTURE_CHOICE, "b2c3")],
                    strict=True,
                )
            ]
        }
    )
    one = await cb.measure(golden, "sha", jobs=1, engine=engine_path)
    three = await cb.measure(golden, "sha", jobs=3, engine=engine_path)
    assert one.positions == three.positions
    assert one.metrics == three.metrics
    assert set(one.positions["p0"]) == {"12", "14", "16"}
    assert one.positions["p0"]["12"].verdict == "blunder"


async def test_build_from_small_sources(tmp_path: Path, engine_path: Path) -> None:
    puzzles = tmp_path / "puzzles.csv"
    with puzzles.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(_row("a", "fork")))
        writer.writeheader()
        writer.writerow(_row("00001", "fork"))
        writer.writerow(_row("00002", "hangingPiece"))
    games = tmp_path / "games.jsonl"
    games.write_text(
        "".join(
            json.dumps({"fen": fen, "move": move, "rating": 1500}) + "\n"
            for fen, move in [(RECAPTURE_CHOICE, "b2c3"), (QUIET_MIDDLEGAME, "e2d3"), (RECAPTURE_CHOICE, "b2c3")]
        ),
        encoding="utf-8",
    )
    golden = await cb.build(
        puzzles=str(puzzles),
        games=cb.read_games(games),
        themes=("fork", "hangingPiece"),
        per_theme=1,
        game_mistakes=5,
        game_good=5,
        reference_depth=6,
        jobs=2,
        engine=engine_path,
    )
    ids = [p.id for p in golden.positions]
    assert ids[:2] == ["puzzle-00001", "puzzle-00002"]
    assert len([i for i in ids if i.startswith("fixture-")]) == len(cb.FIXTURES)
    assert "game-0003" not in ids  # the duplicate of game-0001
    assert "game-0002" in ids  # Bd3 is a good move
    assert set(golden.sources) == {"puzzle", "fixture", "game"}
    assert all(p.reference.depth == 6 for p in golden.positions)
    queen = next(p for p in golden.positions if p.id == "fixture-scandinavian-qe4")
    assert queen.reference.verdict == "blunder"
    assert queen.reference.cause == "material"


# --------------------------------------------------------------------------- the committed golden set and baseline
def test_golden_set_is_pinned_and_complete() -> None:
    golden = cb.read_golden(cb.GOLDEN)
    assert cb.golden_sha256(cb.GOLDEN) == GOLDEN_SHA256
    ids = [p.id for p in golden.positions]
    assert len(ids) == len(set(ids)) >= 450
    by_source = {s: [p for p in golden.positions if p.source == s] for s in ("puzzle", "fixture", "game")}
    assert len(by_source["puzzle"]) == len(cb.DEFAULT_THEMES) * cb.PER_THEME
    assert len(by_source["fixture"]) == len(cb.FIXTURES)
    assert len(by_source["game"]) >= 100
    assert all(cb.MIN_REFERENCE_DEPTH <= p.reference.depth <= cb.REFERENCE_DEPTH for p in golden.positions)
    assert sum(p.reference.depth == cb.REFERENCE_DEPTH for p in golden.positions) >= 0.95 * len(ids)
    assert {p.reference.verdict for p in golden.positions} == {"good", "inaccuracy", "mistake", "blunder"}
    assert all(cb.is_quiet_positional_mistake(p.reference) or p.reference.verdict == "good" for p in by_source["game"])
    assert "CC0" in golden.sources["puzzle"]
    assert "CC0" in golden.sources["game"]


def test_baseline_belongs_to_the_golden_set_and_is_consistent() -> None:
    golden = cb.read_golden(cb.GOLDEN)
    baseline = cb.Results.model_validate_json(cb.BASELINE.read_text(encoding="utf-8"))
    assert baseline.golden_sha256 == cb.golden_sha256(cb.GOLDEN)
    assert set(baseline.positions) == {p.id for p in golden.positions}
    assert baseline.metrics == cb.compute_metrics(golden, baseline.positions)
    assert (baseline.depths, baseline.coach_depth, baseline.multipv, baseline.hash_mb) == ([12, 14, 16], 12, 3, 16)


def test_ci_runs_the_gate() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "python -m tools.coachbench run --jobs 4 --subset ci --check tests/data/coachbench_baseline.json" in workflow


def test_ci_subset_takes_every_fixture_and_a_fifth_of_the_rest() -> None:
    golden = cb.read_golden(cb.GOLDEN)
    sub = cb.ci_subset(golden)
    ids = [p.id for p in sub.positions]
    assert ids == [p.id for p in cb.ci_subset(golden).positions]  # deterministic
    by_source = {s: [p for p in golden.positions if p.source == s] for s in ("fixture", "puzzle", "game")}
    assert {p.id for p in by_source["fixture"]} <= set(ids)
    for source in ("puzzle", "game"):
        chosen = [p.id for p in sub.positions if p.source == source]
        assert chosen == [p.id for p in by_source[source][:: cb.CI_EVERY]]  # every fifth, in file order
    assert 90 <= len(ids) <= 120  # about a fifth of the 507: the CI gate takes minutes, not a quarter of an hour


def test_the_baseline_restricted_to_a_subset_is_what_the_subset_measures() -> None:
    """Each position is analysed after ucinewgame, so a subset's results are the baseline's own (§11.3)."""
    golden = cb.read_golden(cb.GOLDEN)
    baseline = cb.Results.model_validate_json(cb.BASELINE.read_text(encoding="utf-8"))
    sub = cb.ci_subset(golden)
    restricted = cb.restrict(baseline, sub)
    assert set(restricted.positions) == {p.id for p in sub.positions}
    assert restricted.metrics == cb.compute_metrics(sub, restricted.positions)
    assert restricted.golden_sha256 == baseline.golden_sha256
    assert cb.check(restricted, restricted) == []


def test_a_subset_cannot_become_the_baseline(tmp_path: Path) -> None:
    out = tmp_path / "baseline.json"
    assert cb.main(["run", "--subset", "ci", "--write-baseline", str(out)]) == 2
    assert not out.exists()
