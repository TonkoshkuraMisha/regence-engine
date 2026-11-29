"""Game-play harness: SPRT between two refs, gauntlet against anchors, verification of a PGN (ARCHITECTURE §9).

uv run python -m tools.match sprt --base <ref> --dev <ref> [--tc stc|ltc] [--bounds gainer|nonreg]
uv run python -m tools.match gauntlet --engine <ref> [--pairs N]
uv run python -m tools.match verify <games.pgn> --engine <name> [--elo0 E0 --elo1 E1] [--log fastchess.log]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import psutil

from tools.build import BenchGuardError, BuiltEngine, build_ref
from tools.fetch import CACHE, ensure_anchor, ensure_book, ensure_fastchess
from tools.pgn import pair_points, parse_pgn
from tools.pins import ANCHORS, FASTCHESS_VERSION, GAUNTLET_BOOK, SPRT_BOOK
from tools.proc import spawn_tied
from tools.sprt import (
    AnchorResult,
    Pentanomial,
    Verdict,
    elo_interval,
    fit_rating,
    llr,
    sprt_bounds,
    verdict,
)


@dataclass(frozen=True)
class TimeControl:
    tc: str
    hash_mb: int


TIME_CONTROLS = {"stc": TimeControl("8+0.08", 16), "ltc": TimeControl("40+0.4", 64)}
GAUNTLET_TC = TimeControl("10+0.1", 16)
BOUNDS = {"gainer": (0.0, 5.0), "nonreg": (-5.0, 0.0)}
ALPHA = BETA = 0.05
OPENING_SEED = 20261118
# fishtest rules (ARCHITECTURE §9.3)
ADJUDICATION = ["-resign", "movecount=3", "score=600", "twosided=true"]
ADJUDICATION += ["-draw", "movenumber=34", "movecount=8", "score=20"]
MAX_SPRT_ROUNDS = 100_000

_LLR = re.compile(r"^LLR:\s*(-?\d+(?:\.\d+)?)", re.MULTILINE)
LLR_PRINT_TOLERANCE = 0.005


def default_concurrency() -> int:
    physical = psutil.cpu_count(logical=False) or 2
    return max(1, physical - 1)


def _match_dir(kind: str) -> Path:
    d = CACHE / "matches" / f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _run_fastchess(args: list[str], log: Path) -> int:
    cmd = [str(ensure_fastchess()), *args]
    print(" ".join(cmd), file=sys.stderr)
    with log.open("w", encoding="utf-8") as out:
        out.write(f"# fastchess {FASTCHESS_VERSION}\n# {' '.join(cmd)}\n")
        proc = spawn_tied(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.stdout is not None  # stdout=PIPE was requested
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            out.write(line)
            out.flush()
        return proc.wait()


def fastchess_llr(log_text: str) -> float | None:
    """The last LLR value fastchess printed (e.g. `LLR: -0.12 (-3.9%) (-2.94, 2.94) [0.00, 5.00]`), if any."""
    found = _LLR.findall(log_text)
    return float(found[-1]) if found else None


def fastchess_verdict(value: float, bounds: tuple[float, float]) -> Verdict:
    """Verdict of a printed LLR: fastchess rounds to 2 decimals, so a bound counts as reached within 0.005."""
    lower, upper = bounds
    return verdict(value, (lower + LLR_PRINT_TOLERANCE, upper - LLR_PRINT_TOLERANCE))


def engine_options(options: Sequence[str]) -> list[str]:
    """`NAME=VALUE` UCI options of one match side as fastchess `option.NAME=VALUE` arguments."""
    out: list[str] = []
    for opt in options:
        name, sep, value = opt.partition("=")
        if not sep or not name.strip():
            raise ValueError(f"engine option must be NAME=VALUE, got {opt!r}")
        out.append(f"option.{name}={value}")
    return out


def threads_of(options: Sequence[str]) -> int:
    """The `Threads=N` value among UCI options (1 when absent)."""
    for opt in options:
        name, _, value = opt.partition("=")
        if name.strip().lower() == "threads":
            return max(1, int(value))
    return 1


def _engine_args(engine: BuiltEngine | Path, name: str, options: Sequence[str] = ()) -> list[str]:
    path = engine.path if isinstance(engine, BuiltEngine) else engine
    return ["-engine", f"cmd={path}", f"name={name}", *engine_options(options)]


def report(pgn: Path, engine: str, elo0: float, elo1: float, log: Path | None) -> dict[str, object]:
    """Recomputes the result from the PGN; compares the verdict with fastchess's LLR when a log is given."""
    paired = pair_points(parse_pgn(pgn.read_text(encoding="utf-8")), engine)
    penta = Pentanomial.from_pair_points(paired.points)
    est = elo_interval(penta)
    bounds = sprt_bounds(ALPHA, BETA)
    ours = llr(penta, elo0, elo1)
    summary: dict[str, object] = {
        "engine": engine,
        "pairs": penta.pairs,
        "games": penta.games,
        "unpaired_games": paired.unpaired,
        "pentanomial": list(penta.counts),
        "elo": est.elo,
        "elo_95": [est.lower, est.upper],
        "bounds_elo": [elo0, elo1],
        "llr": ours,
        "llr_bounds": list(bounds),
        "verdict": verdict(ours, bounds).value,
    }
    if log is not None:
        theirs = fastchess_llr(log.read_text(encoding="utf-8"))
        summary["fastchess_llr"] = theirs
        summary["fastchess_verdict"] = None if theirs is None else fastchess_verdict(theirs, bounds).value
        summary["verdicts_agree"] = theirs is not None and fastchess_verdict(theirs, bounds) is verdict(ours, bounds)
    return summary


def cmd_sprt(a: argparse.Namespace) -> int:
    tc = TIME_CONTROLS[a.tc]
    elo0, elo1 = BOUNDS[a.bounds]
    base = build_ref(a.base, a.base_bench)
    dev = build_ref(a.dev, a.dev_bench)
    book = ensure_book(SPRT_BOOK)
    with_options = "-opt" if a.dev_option or a.base_option else ""
    out = _match_dir(f"sprt-{a.tc}{with_options}-{dev.sha[:8]}-vs-{base.sha[:8]}")
    pgn, log = out / "games.pgn", out / "fastchess.log"
    cores = psutil.cpu_count(logical=False) or 1
    threads = max(threads_of(a.dev_option), threads_of(a.base_option))
    if a.concurrency * threads > cores:
        print(f"warning: {a.concurrency} games x {threads} threads > {cores} cores", file=sys.stderr)
    args = [
        *_engine_args(dev, "dev", a.dev_option),
        *_engine_args(base, "base", a.base_option),
        "-each", f"tc={tc.tc}", f"option.Hash={tc.hash_mb}", "proto=uci",
        "-openings", f"file={book}", "format=epd", "order=random",
        "-srand", str(OPENING_SEED),
        "-rounds", str(MAX_SPRT_ROUNDS), "-repeat",
        "-concurrency", str(a.concurrency),
        "-sprt", f"elo0={elo0}", f"elo1={elo1}", f"alpha={ALPHA}", f"beta={BETA}", "model=logistic",
        *ADJUDICATION,
        "-recover",
        "-config", f"outname={out / 'config.json'}",
        "-pgnout", f"file={pgn}", "notation=san",
    ]  # fmt: skip
    code = _run_fastchess(args, log)
    summary: dict[str, object] = {
        "base": [base.ref, base.sha, base.bench],
        "dev": [dev.ref, dev.sha, dev.bench],
        "tc": tc.tc,
        "options": {"dev": a.dev_option, "base": a.base_option},
    }
    summary |= report(pgn, "dev", elo0, elo1, log)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if code != 0:
        print(f"fastchess exited with {code}", file=sys.stderr)
        return code
    return 0 if summary.get("verdicts_agree") else 3


def cmd_gauntlet(a: argparse.Namespace) -> int:
    engine = build_ref(a.engine, a.expect_bench)
    anchors = [x for x in ANCHORS if not a.anchors or x.name in a.anchors.split(",")]
    paths = {x.name: ensure_anchor(x) for x in anchors}
    book = ensure_book(GAUNTLET_BOOK)
    out = _match_dir(f"gauntlet-{engine.sha[:8]}")
    pgn, log = out / "games.pgn", out / "fastchess.log"
    args = [*_engine_args(engine, "regence")]
    for x in anchors:
        args += _engine_args(paths[x.name], x.name)  # one search thread by default
    args += [
        "-tournament", "gauntlet", "-seeds", "1",
        "-each", f"tc={GAUNTLET_TC.tc}", f"option.Hash={GAUNTLET_TC.hash_mb}", "proto=uci",
        "-openings", f"file={book}", "format=epd", "order=random",
        "-srand", str(OPENING_SEED),
        "-rounds", str(a.pairs), "-repeat",
        "-concurrency", str(a.concurrency),
        *ADJUDICATION,
        "-recover",
        "-config", f"outname={out / 'config.json'}",
        "-pgnout", f"file={pgn}", "notation=san",
    ]  # fmt: skip
    code = _run_fastchess(args, log)
    games = parse_pgn(pgn.read_text(encoding="utf-8"))
    results = []
    per_anchor: dict[str, object] = {}
    for x in anchors:
        mine = [g for g in games if x.name in (g.white, g.black)]
        paired = pair_points(mine, "regence")
        penta = Pentanomial.from_pair_points(paired.points)
        results.append(AnchorResult(x.name, x.rating, x.uncertainty, penta))
        per_anchor[x.name] = {
            "rating": x.rating,
            "pentanomial": list(penta.counts),
            "score": penta.mean if penta.pairs else None,
            "unpaired_games": paired.unpaired,
        }
    fit = fit_rating(results)
    summary = {
        "engine": [engine.ref, engine.sha, engine.bench],
        "tc": GAUNTLET_TC.tc,
        "anchors": per_anchor,
        "rating": fit.rating,
        "rating_95": [fit.lower, fit.upper],
        "sigma_stat": fit.sigma_stat,
        "sigma_anchor": fit.sigma_anchor,
        "flagged": list(fit.flagged),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return code


def cmd_verify(a: argparse.Namespace) -> int:
    summary = report(Path(a.pgn), a.engine, a.elo0, a.elo1, Path(a.log) if a.log else None)
    print(json.dumps(summary, indent=2))
    return 0 if summary.get("verdicts_agree", True) else 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sprt", help="SPRT between two git refs")
    s.add_argument("--base", required=True)
    s.add_argument("--dev", required=True)
    s.add_argument("--tc", choices=sorted(TIME_CONTROLS), default="stc")
    s.add_argument("--bounds", choices=sorted(BOUNDS), default="gainer")
    s.add_argument("--base-bench", type=int)
    s.add_argument("--dev-bench", type=int)
    s.add_argument("--concurrency", type=int, default=default_concurrency())
    s.add_argument(
        "--dev-option", action="append", default=[], metavar="NAME=VALUE", help="UCI option of dev (repeatable)"
    )
    s.add_argument("--base-option", action="append", default=[], metavar="NAME=VALUE", help="UCI option of base")
    s.set_defaults(func=cmd_sprt)

    g = sub.add_parser("gauntlet", help="rate one ref against the pinned anchors")
    g.add_argument("--engine", required=True)
    g.add_argument("--expect-bench", type=int)
    g.add_argument("--pairs", type=int, default=200, help="game pairs per anchor")
    g.add_argument("--anchors", help="comma-separated subset of anchor names")
    g.add_argument("--concurrency", type=int, default=default_concurrency())
    g.set_defaults(func=cmd_gauntlet)

    v = sub.add_parser("verify", help="recompute statistics from a PGN")
    v.add_argument("pgn")
    v.add_argument("--engine", required=True)
    v.add_argument("--elo0", type=float, default=0.0)
    v.add_argument("--elo1", type=float, default=5.0)
    v.add_argument("--log")
    v.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    try:
        code: int = args.func(args)
    except BenchGuardError as e:
        print(f"bench guard: {e}", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
