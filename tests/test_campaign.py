"""SPRT campaigns (ARCHITECTURE §9.6): campaign files, chunk bookkeeping and the verdict over all chunks.

No fastchess and no engine: these tests pin what a campaign plays and how interrupted chunks are counted.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from regence_sdk import find_engine_binary
from tools.build import BuiltEngine
from tools.campaign import (
    CAMPAIGNS,
    Campaign,
    GauntletJob,
    Job,
    campaign_files,
    campaign_finished,
    commit_engines,
    fastchess_args,
    gauntlet_anchors,
    gauntlet_chunk_rounds,
    gauntlet_fastchess_args,
    gauntlet_status,
    job_concurrency,
    job_status,
    load_campaign,
    needs_syzygy,
    next_chunk_index,
    prepare_campaign,
    resolve_options,
    results_table,
    status_line,
    syzygy_pins,
    syzygy_url,
    tally,
    uci_option_defaults,
    verify_files,
)
from tools.fetch import REPO_ROOT
from tools.match import OPENING_SEED, threads_of
from tools.pins import ANCHORS
from tools.sprt import Pentanomial

SHA_A = "a" * 40
SHA_B = "b" * 40


def _job(**kw: object) -> Job:
    fields: dict[str, object] = {"id": "j", "title": "t", "base": SHA_A, "dev": SHA_B, "bounds": "gainer"} | kw
    return Job.model_validate(fields)


def _game(fen: int, white: str, result: str, rnd: int) -> str:
    black = "base" if white == "dev" else "dev"
    return (
        f'[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n[Round "{rnd}"]\n'
        f'[FEN "8/8/8/8/8/8/8/{fen}K6k w - - 0 1"]\n\n1. Kb1 {result}\n\n'
    )


def _pair(fen: int, rnd: int, dev_points: float) -> str:
    """Two colour-reversed games in which `dev` scores `dev_points` (0, 1 or 2)."""
    first = {2.0: "1-0", 1.0: "1/2-1/2", 0.0: "0-1"}[dev_points]
    second = {2.0: "0-1", 1.0: "1/2-1/2", 0.0: "1-0"}[dev_points]
    return _game(fen, "dev", first, rnd) + _game(fen, "base", second, rnd)


def _chunk(job_dir: Path, index: int, text: str) -> Path:
    chunk = job_dir / f"chunk-{index:04d}"
    chunk.mkdir(parents=True)
    (chunk / "games.pgn").write_text(text, encoding="utf-8")
    return chunk


def test_every_campaign_file_is_valid() -> None:
    files = sorted(CAMPAIGNS.glob("*.json"))
    assert files
    for path in files:
        c = load_campaign(path)
        assert c.name == path.stem
        assert c.jobs


def test_campaign_rejects_unknown_engines_duplicates_and_bad_options(tmp_path: Path) -> None:
    good = {"name": "x", "engines_branch": "e", "results_branch": "r", "engines": {SHA_A: {"bench": 1}}}
    job = {"id": "j", "title": "t", "base": SHA_A, "dev": SHA_A, "bounds": "nonreg"}
    path = tmp_path / "x.json"

    path.write_text(json.dumps(good | {"jobs": [job | {"dev": SHA_B}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="not listed"):
        load_campaign(path)
    path.write_text(json.dumps(good | {"jobs": [job, job]}), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_campaign(path)
    path.write_text(json.dumps(good | {"jobs": [job | {"dev_options": ["Threads"]}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="NAME=VALUE"):
        load_campaign(path)
    path.write_text(json.dumps(good | {"jobs": [job | {"extra": 1}]}), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_campaign(path)
    path.write_text(json.dumps(good | {"jobs": [job]}), encoding="utf-8")
    assert isinstance(load_campaign(path), Campaign)


def test_threads_set_the_number_of_games_at_once() -> None:
    assert threads_of([]) == 1
    assert threads_of(["Hash=16", "threads=4"]) == 4
    assert job_concurrency(_job(), 11) == 11
    assert job_concurrency(_job(dev_options=("Threads=4",)), 11) == 2
    assert job_concurrency(_job(base_options=("Threads=8",)), 4) == 1


def test_syzygy_placeholder_is_resolved() -> None:
    job = _job(dev_options=("SyzygyPath={syzygy}", "Hash=16"))
    assert needs_syzygy(job)
    assert not needs_syzygy(_job())
    assert resolve_options(job.dev_options, Path("T")) == ["SyzygyPath=T", "Hash=16"]
    with pytest.raises(ValueError, match="tablebase"):
        resolve_options(job.dev_options, None)


def test_repo_placeholder_is_the_clone_root() -> None:
    options = ("BookFile={repo}/regence_sdk/books/human.rgbook", "BotMode=true")
    assert resolve_options(options, None, repo=Path("R")) == [
        f"BookFile={Path('R').as_posix()}/regence_sdk/books/human.rgbook",
        "BotMode=true",
    ]


def test_pinned_files_are_verified_before_playing(tmp_path: Path) -> None:
    (tmp_path / "books").mkdir()
    (tmp_path / "books" / "b.rgbook").write_bytes(b"book")
    digest = hashlib.sha256(b"book").hexdigest()
    ok = Campaign.model_validate(
        {"name": "c", "engines_branch": "e", "results_branch": "r", "engines": {}, "jobs": [],
         "files": {"books/b.rgbook": digest}}
    )  # fmt: skip
    verify_files(ok, tmp_path)
    bad = ok.model_copy(update={"files": {"books/b.rgbook": "0" * 64}})
    with pytest.raises(ValueError, match=r"books/b.rgbook"):
        verify_files(bad, tmp_path)
    missing = ok.model_copy(update={"files": {"books/none.rgbook": digest}})
    with pytest.raises(ValueError, match=r"books/none.rgbook"):
        verify_files(missing, tmp_path)
    with pytest.raises(ValueError, match="sha256"):
        Campaign.model_validate(
            {"name": "c", "engines_branch": "e", "results_branch": "r", "engines": {}, "jobs": [],
             "files": {"x": "nothex"}}
        )  # fmt: skip


def test_syzygy_pins_cover_every_table_up_to_five_pieces() -> None:
    pins = syzygy_pins()
    assert len(pins) == 290  # 145 WDL + 145 DTZ files
    for name, (size, sha) in pins.items():
        found = re.fullmatch(r"(K[QRBNP]*)v(K[QRBNP]*)\.(rtbw|rtbz)", name)
        assert found is not None, name
        assert 3 <= len(found[1]) + len(found[2]) <= 5
        assert size > 0
        assert re.fullmatch(r"[0-9a-f]{64}", sha)
    assert sum(n.endswith(".rtbz") for n in pins) == 145
    assert syzygy_url("KQvK.rtbw").endswith("/3-4-5-wdl/KQvK.rtbw")
    assert syzygy_url("KQvK.rtbz").endswith("/3-4-5-dtz/KQvK.rtbz")


def test_tally_sums_chunks_and_drops_unpaired_games(tmp_path: Path) -> None:
    _chunk(tmp_path, 0, _pair(1, 1, 2.0) + _pair(2, 2, 1.0) + _game(3, "dev", "1-0", 3))  # interrupted chunk
    _chunk(tmp_path, 1, _pair(1, 1, 0.0) + _pair(2, 2, 2.0))  # same openings again in another chunk
    penta, unpaired = tally(tmp_path)
    assert penta == Pentanomial((1, 0, 1, 0, 2))
    assert unpaired == 1


def test_next_chunk_continues_after_the_last_one_and_reuses_an_empty_one(tmp_path: Path) -> None:
    assert next_chunk_index(tmp_path) == 0
    _chunk(tmp_path, 0, _pair(1, 1, 1.0))
    assert next_chunk_index(tmp_path) == 1
    empty = _chunk(tmp_path, 1, "")
    assert next_chunk_index(tmp_path) == 1
    assert not empty.exists()
    (tmp_path / "chunk-0001").mkdir()  # killed before fastchess wrote a game
    assert next_chunk_index(tmp_path) == 1


def test_job_status_decides_over_all_chunks(tmp_path: Path) -> None:
    job = _job(max_games=10_000)
    assert job_status(job, tmp_path, "pending").state == "pending"
    _chunk(tmp_path, 0, "".join(_pair(i % 50, i, 2.0 if i % 3 else 1.0) for i in range(300)))
    s = job_status(job, tmp_path, "running")
    assert s.state == "done"
    assert s.verdict == "H1"
    assert s.games == 600
    assert s.elo is not None
    assert s.elo > 0

    capped = job_status(_job(bounds="nonreg", max_games=4), tmp_path / "none", "running")
    assert capped.state == "running"
    _chunk(tmp_path / "few", 0, _pair(1, 1, 1.0) + _pair(2, 2, 1.0))
    s = job_status(_job(bounds="nonreg", max_games=4), tmp_path / "few", "running")
    assert (s.state, s.verdict) == ("done", "inconclusive")


def test_status_line_reports_done_only_after_the_runner_finished_the_job(tmp_path: Path) -> None:
    job = _job(id="j", max_games=10_000)
    assert status_line(job, tmp_path).split()[:2] == ["j", "pending"]
    # The runner decides at the end of a chunk; a chunk still being played may cross a bound and fall back.
    _chunk(tmp_path, 0, "".join(_pair(i % 50, i, 2.0 if i % 3 else 1.0) for i in range(300)))
    line = status_line(job, tmp_path)
    assert line.split()[:3] == ["j", "running", "H1?"]
    assert "games    600" in line
    (tmp_path / "done").write_text("{}", encoding="utf-8")
    assert status_line(job, tmp_path).split()[:3] == ["j", "done", "H1"]


def test_fastchess_args_play_one_chunk_with_its_own_seed(tmp_path: Path) -> None:
    dev = BuiltEngine("d", SHA_B, tmp_path / "dev.exe", 1)
    base = BuiltEngine("b", SHA_A, tmp_path / "base.exe", 1)
    job = _job(tc="stc")
    args = fastchess_args(job, dev, base, (["Threads=4"], []), tmp_path / "c", 7, 3, tmp_path / "book.epd", 50)
    joined = " ".join(args)
    assert args[args.index("-srand") + 1] == str(OPENING_SEED + 7)
    assert args[args.index("-rounds") + 1] == "50"
    assert args[args.index("-concurrency") + 1] == "3"
    assert "-sprt" not in args  # the verdict is taken over every chunk, not inside one
    assert "name=dev option.Threads=4 -engine" in joined
    assert "tc=8+0.08" in joined


def test_every_campaign_runs_in_name_order_and_finished_ones_are_skipped(tmp_path: Path) -> None:
    for name in ["2026-12-01", "2026-11-22", "2026-11-30"]:
        (tmp_path / f"{name}.json").write_text("{}", encoding="utf-8")
    assert [p.stem for p in campaign_files(None, tmp_path)] == ["2026-11-22", "2026-11-30", "2026-12-01"]
    assert campaign_files("2026-11-30", tmp_path) == [tmp_path / "2026-11-30.json"]
    with pytest.raises(FileNotFoundError):
        campaign_files(None, tmp_path / "empty")

    c = Campaign.model_validate(
        {
            "name": "c",
            "engines_branch": "e",
            "results_branch": "r",
            "engines": {SHA_A: {"bench": 1}},
            "jobs": [
                _job(id="a", base=SHA_A, dev=SHA_A).model_dump(),
                _job(id="b", base=SHA_A, dev=SHA_A).model_dump(),
            ],
        }
    )
    root = tmp_path / "results"
    assert not campaign_finished(c, root)
    for job in ("a", "b"):
        (root / "c" / job).mkdir(parents=True)
        (root / "c" / job / "done").write_text("{}", encoding="utf-8")
    assert campaign_finished(c, root)


# --------------------------------------------------------------------------------------------- gauntlet jobs


def _gauntlet(**kw: object) -> GauntletJob:
    fields: dict[str, object] = {"kind": "gauntlet", "id": "g", "title": "t", "engine": SHA_A} | kw
    return GauntletJob.model_validate(fields)


def _anchor_game(anchor: str, fen: int, regence_white: bool, result: str, rnd: int) -> str:
    white, black = ("regence", anchor) if regence_white else (anchor, "regence")
    return (
        f'[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n[Round "{rnd}"]\n'
        f'[FEN "8/8/8/8/8/8/8/{fen}K6k w - - 0 1"]\n\n1. Kb1 {result}\n\n'
    )


def _anchor_pair(anchor: str, fen: int, rnd: int, regence_points: float) -> str:
    first = {2.0: "1-0", 1.0: "1/2-1/2", 0.0: "0-1"}[regence_points]
    second = {2.0: "0-1", 1.0: "1/2-1/2", 0.0: "1-0"}[regence_points]
    return _anchor_game(anchor, fen, True, first, rnd) + _anchor_game(anchor, fen, False, second, rnd)


def test_campaign_files_mix_sprt_and_gauntlet_jobs(tmp_path: Path) -> None:
    good = {"name": "x", "engines_branch": "e", "results_branch": "r", "engines": {SHA_A: {"bench": 1}}}
    sprt = {"id": "s", "title": "t", "base": SHA_A, "dev": SHA_A, "bounds": "nonreg"}  # kind defaults to sprt
    gauntlet = {"kind": "gauntlet", "id": "g", "title": "t", "engine": SHA_A, "options": ["BotMode=true"]}
    path = tmp_path / "x.json"
    path.write_text(json.dumps(good | {"jobs": [sprt, gauntlet]}), encoding="utf-8")
    c = load_campaign(path)
    assert isinstance(c.jobs[0], Job)
    assert isinstance(c.jobs[1], GauntletJob)
    assert c.jobs[1].pairs == 200
    assert c.jobs[1].anchors == ()

    path.write_text(json.dumps(good | {"jobs": [gauntlet | {"anchors": ["stash-99"]}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="stash-99"):
        load_campaign(path)
    path.write_text(json.dumps(good | {"jobs": [gauntlet | {"engine": SHA_B}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="not listed"):
        load_campaign(path)
    path.write_text(json.dumps(good | {"jobs": [gauntlet | {"kind": "match"}]}), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_campaign(path)


def test_gauntlet_anchors_and_chunk_rounds() -> None:
    every = [a.name for a in ANCHORS]
    assert [a.name for a in gauntlet_anchors(_gauntlet())] == every
    assert [a.name for a in gauntlet_anchors(_gauntlet(anchors=["stash-21", "stash-17"]))] == ["stash-17", "stash-21"]
    assert gauntlet_chunk_rounds(200, 5, remaining=200) == 40
    assert gauntlet_chunk_rounds(200, 5, remaining=7) == 7
    assert gauntlet_chunk_rounds(3, 5, remaining=50) == 1
    assert job_concurrency(_gauntlet(options=["Threads=4", "BotMode=true"]), 11) == 2


def test_gauntlet_status_fits_the_rating_over_every_chunk(tmp_path: Path) -> None:
    job = _gauntlet(anchors=["stash-17", "stash-21"], pairs=40)
    assert gauntlet_status(job, tmp_path, "pending").state == "pending"
    # 25 pairs against each anchor in two chunks: 1.5/2 against the weaker one, 0.5/2 against the stronger one.
    first = "".join(_anchor_pair("stash-17", i, i, 2.0 if i % 2 else 1.0) for i in range(15))
    first += "".join(_anchor_pair("stash-21", i, i, 0.0 if i % 2 else 1.0) for i in range(15))
    _chunk(tmp_path, 0, first + _anchor_game("stash-17", 99, True, "1-0", 16))  # interrupted pair
    second = "".join(_anchor_pair("stash-17", 20 + i, i, 2.0 if i % 2 else 1.0) for i in range(10))
    second += "".join(_anchor_pair("stash-21", 20 + i, i, 0.0 if i % 2 else 1.0) for i in range(10))
    _chunk(tmp_path, 1, second)
    s = gauntlet_status(job, tmp_path, "running")
    assert s.state == "running"
    assert s.min_pairs == 25
    assert s.unpaired_games == 1
    assert s.anchors["stash-17"].pentanomial == (0, 0, 13, 0, 12)
    assert s.anchors["stash-21"].pentanomial == (12, 0, 13, 0, 0)
    assert s.rating is not None
    assert 2296 < s.rating < 2713  # between the two anchors
    assert s.rating_95 is not None
    assert s.rating_95[0] < s.rating < s.rating_95[1]
    done = gauntlet_status(_gauntlet(anchors=["stash-17", "stash-21"], pairs=25), tmp_path, "running")
    assert done.state == "done"


def test_gauntlet_fastchess_args(tmp_path: Path) -> None:
    engine = BuiltEngine("e", SHA_A, tmp_path / "regence.exe", 1)
    anchors = [(a, tmp_path / f"{a.name}.exe") for a in ANCHORS[:2]]
    job = _gauntlet(options=["BotMode=true", "TargetElo=1600"])
    args = gauntlet_fastchess_args(job, engine, anchors, tmp_path / "c", 3, 2, tmp_path / "book.epd", 40)
    joined = " ".join(args)
    assert f"cmd={engine.path} name=regence option.BotMode=true option.TargetElo=1600 -engine" in joined
    assert args.count("-engine") == 3
    assert args[args.index("-tournament") + 1] == "gauntlet"
    assert args[args.index("-rounds") + 1] == "40"
    assert args[args.index("-srand") + 1] == str(OPENING_SEED + 3)
    assert "tc=10+0.1" in joined
    assert "-sprt" not in args
    assert "-openings" in args
    from_start = gauntlet_fastchess_args(
        _gauntlet(openings="startpos", options=["BookFile={repo}/b.rgbook"]),
        engine, anchors, tmp_path / "c", 3, 2, tmp_path / "book.epd", 40,
    )  # fmt: skip
    assert "-openings" not in from_start  # the bot's human book varies the games
    assert f"option.BookFile={REPO_ROOT.as_posix()}/b.rgbook" in from_start
    with pytest.raises(ValueError, match="openings"):
        _gauntlet(openings="book2")


# --------------------------------------------------------------------------------------------- preparing a campaign


def test_prepare_resolves_refs_builds_once_and_pins_binaries(tmp_path: Path) -> None:
    shas = {"master": SHA_A, "feature": SHA_B, "abc123": SHA_B}
    built: list[tuple[str, int | None]] = []

    def build(sha: str, bench: int | None) -> BuiltEngine:
        built.append((sha, bench))
        path = tmp_path / f"regence-{sha[:12]}.exe"
        path.write_bytes(sha.encode())
        return BuiltEngine(ref=sha[:12], sha=sha, path=path, bench=bench or 777)

    draft = {
        "name": "2030-01-01",
        "benches": {"feature": 555},
        "jobs": [
            {"id": "s", "title": "t", "base": "master", "dev": "feature", "bounds": "gainer"},
            {"kind": "gauntlet", "id": "g", "title": "t", "engine": "abc123", "options": ["BotMode=true"]},
        ],
    }
    c, binaries = prepare_campaign(
        draft, resolve=shas.__getitem__, build=build, engine_options=lambda path: {"Temperature": "10"}
    )
    assert sorted(built) == sorted([(SHA_A, None), (SHA_B, 555)])  # abc123 is the same commit as feature
    assert c.engines_branch == "sprt-engines"
    assert c.results_branch == "sprt-results"
    sprt, gauntlet = c.jobs
    assert isinstance(sprt, Job)
    assert (sprt.base, sprt.dev) == (SHA_A, SHA_B)
    assert isinstance(gauntlet, GauntletJob)
    assert gauntlet.engine == SHA_B
    assert c.engines[SHA_B].bench == 555
    assert c.engines[SHA_A].bench == 777
    assert c.engines[SHA_A].win32_sha256 == hashlib.sha256(SHA_A.encode()).hexdigest()
    assert binaries == {SHA_A: tmp_path / f"regence-{SHA_A[:12]}.exe", SHA_B: tmp_path / f"regence-{SHA_B[:12]}.exe"}
    with pytest.raises(ValueError, match="engines"):
        prepare_campaign(draft | {"engines": {}}, resolve=shas.__getitem__, build=build)


def _bot_draft(options: list[str], *, kind: str = "gauntlet") -> dict[str, object]:
    if kind == "gauntlet":
        job: dict[str, object] = {"kind": "gauntlet", "id": "g", "title": "t", "engine": "x", "options": options}
    else:
        job = {"id": "s", "title": "t", "base": "x", "dev": "x", "bounds": "gainer", "dev_options": options}
    return {"name": "bots", "jobs": [job]}


@pytest.mark.parametrize(
    ("options", "default", "kind"),
    [
        (["BotMode=true", "TargetElo=2000"], "0", "gauntlet"),  # the 2026-12-18 campaign: default 0, not set
        (["UCI_LimitStrength=true", "UCI_Elo=1500", "Temperature=0"], "10", "gauntlet"),
        (["botmode=TRUE"], "0", "gauntlet"),  # option names and check values are case-insensitive in UCI
        (["BotMode=true"], "0", "sprt"),
    ],
)
def test_prepare_refuses_a_bot_that_plays_the_best_move(
    tmp_path: Path, options: list[str], default: str, kind: str
) -> None:
    built = BuiltEngine("e", SHA_A, tmp_path / "regence.exe", 500127)
    (tmp_path / "regence.exe").write_bytes(b"x")
    with pytest.raises(ValueError, match="Temperature"):
        prepare_campaign(
            _bot_draft(options, kind=kind),
            resolve=lambda ref: SHA_A,
            build=lambda sha, bench: built,
            engine_options=lambda path: {"Temperature": default},
        )


@pytest.mark.parametrize(
    ("options", "default"),
    [
        (["BotMode=true", "TargetElo=2000"], "10"),
        (["BotMode=true", "Temperature=12"], "0"),
        (["BotMode=false", "Temperature=0"], "0"),
        (["Hash=64"], "0"),
    ],
)
def test_prepare_accepts_bots_that_sample_and_plain_engines(tmp_path: Path, options: list[str], default: str) -> None:
    built = BuiltEngine("e", SHA_A, tmp_path / "regence.exe", 500127)
    (tmp_path / "regence.exe").write_bytes(b"x")
    probed: list[Path] = []

    def engine_options(path: Path) -> dict[str, str]:
        probed.append(path)
        return {"Temperature": default}

    c, _ = prepare_campaign(
        _bot_draft(options), resolve=lambda ref: SHA_A, build=lambda sha, bench: built, engine_options=engine_options
    )
    assert len(c.jobs) == 1
    bot = any(o.lower() in ("botmode=true", "uci_limitstrength=true") for o in options)
    explicit = any(o.lower().startswith("temperature=") for o in options)
    assert probed == ([tmp_path / "regence.exe"] if bot and not explicit else [])  # the engine runs only when needed


def test_uci_option_defaults_reads_the_engine_declarations() -> None:
    defaults = uci_option_defaults(find_engine_binary())
    assert defaults["Temperature"] == "10"
    assert defaults["BotMode"] == "false"
    assert defaults["Move Overhead"] == "10"
    assert defaults["BookFile"] == "<empty>"
    assert "Clear Hash" not in defaults  # a button has no default


def test_commit_engines_adds_only_missing_binaries(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (repo / "x.txt").write_text("x", encoding="utf-8")
    git("add", "x.txt")
    git("commit", "-q", "-m", "main")
    main = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    git("checkout", "-q", "--orphan", "sprt-engines")
    git("rm", "-rfq", ".")
    (repo / "README.md").write_text("engines", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-q", "-m", "engines")
    git("checkout", "-q", main)
    a, b = tmp_path / "regence-aaaaaaaaaaaa.exe", tmp_path / "regence-bbbbbbbbbbbb.exe"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    added = commit_engines({SHA_A: a}, "sprt-engines", repo, "c1", tmp_path / "wt")
    assert added == ["regence-aaaaaaaaaaaa.exe"]
    assert commit_engines({SHA_A: a, SHA_B: b}, "sprt-engines", repo, "c2", tmp_path / "wt") == [
        "regence-bbbbbbbbbbbb.exe"
    ]
    assert commit_engines({SHA_A: a, SHA_B: b}, "sprt-engines", repo, "c3", tmp_path / "wt") == []
    files = git("ls-tree", "--name-only", "sprt-engines").split()
    assert files == ["README.md", "regence-aaaaaaaaaaaa.exe", "regence-bbbbbbbbbbbb.exe"]
    assert git("log", "--format=%s", "sprt-engines").splitlines() == [
        "sprt-engines: binaries for campaign c2",
        "sprt-engines: binaries for campaign c1",
        "engines",
    ]
    assert git("status", "--porcelain") == ""  # the main worktree is untouched


def test_results_table_from_published_status_files() -> None:
    sprt = {"id": "a", "title": "t", "state": "done", "verdict": "H1", "games": 860, "elo": 39.4,
            "elo_95": [24.0, 54.9], "llr": 3.03, "llr_bounds": [-2.94, 2.94], "bounds_elo": [0, 5]}  # fmt: skip
    running = sprt | {"id": "b", "state": "running", "verdict": None, "games": 400, "elo": None, "llr": 0.4}
    gauntlet = {"id": "g", "kind": "gauntlet", "title": "t", "state": "running", "games": 120, "min_pairs": 12,
                "rating": 2410.5, "rating_95": [2350.0, 2471.0], "anchors": {}}  # fmt: skip
    docs = {"2026-11-22": {"campaign": "2026-11-22", "updated": "2026-11-23 08:00:00 +0200", "running": "b",
                           "jobs": [sprt, running, gauntlet]}}  # fmt: skip
    lines = results_table(docs)
    assert lines[0] == "== 2026-11-22 (updated 2026-11-23 08:00:00 +0200, running b)"
    assert "a" in lines[1]
    assert "H1" in lines[1]
    assert "+39.4" in lines[1]
    assert "[+24.0, +54.9]" in lines[1]
    assert "b" in lines[2]
    assert "running" in lines[2]
    assert "LLR +0.40" in lines[2]
    assert "g" in lines[3]
    assert "rating 2410" in lines[3]
    assert "12 pairs/anchor" in lines[3]
    assert results_table({}) == ["no campaign results published yet"]


def test_draft_campaigns_prepare_into_valid_campaigns(tmp_path: Path) -> None:
    """Drafts in tools/campaigns/drafts turn into campaigns (refs resolved, engines built) and pin real files."""
    drafts = sorted((REPO_ROOT / "tools" / "campaigns" / "drafts").glob("*.json"))
    assert drafts
    built = BuiltEngine("e", SHA_A, tmp_path / "regence.exe", 500127)
    (tmp_path / "regence.exe").write_bytes(b"x")
    for path in drafts:
        draft = json.loads(path.read_text(encoding="utf-8"))
        c, _ = prepare_campaign(
            draft,
            resolve=lambda ref: SHA_A,
            build=lambda sha, bench: built,
            engine_options=lambda path: {"Temperature": "10"},
        )
        verify_files(c)
        for job in c.jobs:
            if isinstance(job, GauntletJob):
                resolve_options(job.options, None)
                assert gauntlet_anchors(job)  # every named anchor exists
            else:
                resolve_options(job.dev_options, None)
                resolve_options(job.base_options, None)
