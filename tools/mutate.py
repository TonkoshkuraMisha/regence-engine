"""Scripted mutation testing (M14): does the test suite notice when a line of the product is wrong?

Each mutant replaces one exact piece of source text (it must occur exactly once) and names the check that should
fail: the C++ unit tests (`regence_unit`), a pytest selection, or both. A mutant is *killed* when its check fails or
times out, *survived* when the check still passes. The source file is always restored, also on Ctrl-C.

    uv run python -m tools.mutate list                  # the catalogue
    uv run python -m tools.mutate check                 # every mutant still applies to the tree (no build, fast)
    uv run python -m tools.mutate run [--only ID ...] [--report report.md]

`run` rebuilds the engine for C++ mutants (cmake --build build), so it takes a few minutes; the nightly CI job runs
it and opens an issue listing the survivors. Exit code: 0 all killed, 1 a mutant survived, 2 a catalogue error.
mutmut and mull are not used: mutmut does not run on Windows and mull needs Clang plugins MinGW lacks; a curated
catalogue of meaningful mutants also avoids thousands of equivalent ones.
"""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIT = "unit"  # the check "regence_unit passes"
DEFAULT_TIMEOUT_S = 900.0


@dataclass(frozen=True)
class Mutant:
    id: str
    file: str  # repository-relative
    old: str
    new: str
    checks: tuple[str, ...]  # UNIT and/or pytest node ids or files
    why: str

    @property
    def is_cpp(self) -> bool:
        return self.file.startswith("core/")


@dataclass
class Outcome:
    mutant: Mutant
    killed: bool
    seconds: float
    detail: str = ""


@dataclass
class CatalogueError(Exception):
    problems: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return "; ".join(self.problems)


MUTANTS: tuple[Mutant, ...] = (
    Mutant(
        "tt-replace-margin",
        "core/include/tt.hpp",
        "e.depth > depth + 2",
        "e.depth > depth + 20",
        (UNIT,),
        "a shallow entry of another position overwrites a deep entry of the same search",
    ),
    Mutant(
        "json-comma",
        "core/src/json_writer.cpp",
        "if (has_items_.back()) out_ += ',';",
        "",
        (UNIT, "tests/test_uci_extensions.py"),
        "JSON items without separators",
    ),
    Mutant(
        "san-zero-castling",
        "core/src/uci_parse.cpp",
        'if (s == "0-0") s = "O-O";',
        "",
        (UNIT,),
        "replay rejects 0-0",
    ),
    Mutant(
        "parse-int-plus",
        "core/src/uci_parse.cpp",
        "if (first == last || *first < '0' || *first > '9') return false;",
        "if (first == last) return false;",
        (UNIT,),
        'parse_int accepts "+-5"',
    ),
    Mutant(
        "en-passant-origin",
        "core/src/uci_parse.cpp",
        "return b.at(ep) == Piece::NONE && b.at(origin) == Piece::NONE &&",
        "return b.at(ep) == Piece::NONE &&",
        (UNIT,),
        "an en passant square is accepted although the pawn cannot have come from its start square",
    ),
    Mutant(
        "weight-range",
        "core/src/personality_json.cpp",
        '"weights." + w.key, 0, 400',
        '"weights." + w.key, 0, 401',
        (UNIT,),
        "a personality weight of 401 is accepted",
    ),
    Mutant(
        "delta-sign",
        "core/src/analysis.cpp",
        "a.delta_terms[t] = sigma * (a.played_trace.cp[t] - a.best_trace.cp[t]);",
        "a.delta_terms[t] = (a.played_trace.cp[t] - a.best_trace.cp[t]);",
        (UNIT,),
        "delta_trace terms from white's point of view when black moves",
    ),
    Mutant(
        "normalized-clamp",
        "core/src/analysis.cpp",
        "return std::clamp(score, -1900, 1900);",
        "return std::clamp(score, -1800, 1800);",
        (UNIT,),
        "the bounded score of non-mate lines changes",
    ),
    Mutant(
        "complexity-gap-weight",
        "core/src/analysis.cpp",
        "0.25 * g + 0.05 * b",
        "0.20 * g + 0.05 * b",
        (UNIT,),
        "the complexity formula of §5.2 changes",
    ),
    Mutant(
        "see-castling",
        "core/src/search.cpp",
        "if (m.typeOf() == Move::CASTLING) return 0;",
        "",
        (UNIT,),
        "SEE of castling reads the rook as a capture",
    ),
    Mutant(
        "pgn-move-number",
        "regence_sdk/pgn.py",
        r'_MOVE_NUMBER = re.compile(r"^\d+(?:\.+|$)")',
        r'_MOVE_NUMBER = re.compile(r"^\d+\.*")',
        ("tests/test_pgn.py",),
        "0-0 castling loses its first digit",
    ),
    Mutant(
        "boltzmann-cap",
        "regence_sdk/bot_selector.py",
        "return [0.0 if best - s > cap else math.exp((s - best) / temperature) for s in scores]",
        "return [math.exp((s - best) / temperature) for s in scores]",
        ("tests/test_properties.py", "tests/test_bot_personalities.py"),
        "the bot may play a move beyond the blunder cap",
    ),
    Mutant(
        "mirror-ep",
        "regence_sdk/fen.py",
        '_EP_MIRROR = {"3": "6", "6": "3"}',
        '_EP_MIRROR = {"3": "3", "6": "6"}',
        ("tests/test_properties.py", "tests/test_eval_trace.py"),
        "mirrored FEN keeps the en passant rank",
    ),
    Mutant(
        "classify-blunder",
        "regence_sdk/coach_interpreter.py",
        "if wp_loss >= t.blunder_wp:",
        "if wp_loss > t.blunder_wp * 2:",
        ("tests/test_coach_explanations.py",),
        "blunders are reported as mistakes",
    ),
    Mutant(
        "accuracy-formula",
        "regence_sdk/report.py",
        "103.1668 * math.exp(-0.04354 * win_prob_loss)",
        "103.1668 * math.exp(-0.05354 * win_prob_loss)",
        ("tests/test_report.py",),
        "the accuracy of a move changes",
    ),
    Mutant(
        "protocol-major",
        "regence_sdk/engine_client.py",
        "if self.protocol_version != PROTOCOL_VERSION:",
        "if self.protocol_version is None:",
        ("tests/test_protocol_version.py",),
        "the SDK talks to an engine of another protocol major version",
    ),
    Mutant(
        "request-id-check",
        "regence_sdk/engine_client.py",
        "        if got != self._expected_id:",
        "        if got is None and self._expected_id is not None:",
        ("tests/test_request_ids.py",),
        "a reply with another request id is accepted",
    ),
    Mutant(
        "request-id-echo",
        "core/src/uci_ext.cpp",
        "    const std::string tagged = t_request_id ? with_request_id(line, *t_request_id) : std::string();",
        "    const std::string tagged = line;",
        ("tests/test_request_ids.py",),
        "the engine forgets the request id in its replies",
    ),
    Mutant(
        "pool-restart",
        "regence_sdk/engine_pool.py",
        "                pass  # the read poisoned the client: replace the process below",
        "                return client",
        ("tests/test_engine_pool.py",),
        "the pool lends an engine that did not answer the health check",
    ),
    Mutant(
        "pool-backpressure",
        "regence_sdk/engine_pool.py",
        "        if self._idle.empty() and self.waiting >= self.max_waiting:",
        "        if self._idle.empty() and self.waiting > self.max_waiting:",
        ("tests/test_engine_pool.py",),
        "one caller more than max_waiting is queued",
    ),
    Mutant(
        "sparring-mate-result",
        "regence_sdk/sparring.py",
        'return "0-1" if self.to_move == "white" else "1-0"',
        'return "1-0" if self.to_move == "white" else "0-1"',
        ("tests/test_sparring.py",),
        "a mate is scored for the mated side",
    ),
    Mutant(
        "coach-typical-min-games",
        "regence_sdk/coach_interpreter.py",
        "own.total < self.t.typical_min_games",
        "own.total < 1",
        ("tests/test_coach_typical.py",),
        "a share is stated from a handful of book games",
    ),
    Mutant(
        "coach-level-causes",
        "regence_sdk/coach_interpreter.py",
        'DOMAIN_CAUSES: dict[Level, int] = {"beginner": 1, "club": 2, "advanced": 3}',
        'DOMAIN_CAUSES: dict[Level, int] = {"beginner": 1, "club": 3, "advanced": 3}',
        ("tests/test_coach_levels.py",),
        "a club player gets as many causes as an advanced one",
    ),
    Mutant(
        "coach-level-simple",
        "regence_sdk/coach_interpreter.py",
        'simple = self.level == "beginner"',
        'simple = self.level == "never"',
        ("tests/test_coach_levels.py",),
        "a beginner gets the full evaluation vocabulary",
    ),
    Mutant(
        "coach-excellent-causes",
        "regence_sdk/coach_interpreter.py",
        "no_causes = cls in (MoveClassification.BEST, MoveClassification.EXCELLENT)",
        "no_causes = cls in (MoveClassification.BEST,)",
        ("tests/test_coach_explanations.py",),
        "an excellent move is nit-picked with causes",
    ),
    Mutant(
        "analysis-context-hash",
        "core/include/search.hpp",
        "        analysis_.reset();",
        "",
        ("tests/test_uci_extensions.py",),
        "a Hash change keeps the warm analysis table of a styled engine",
    ),
    Mutant(
        "analysis-context-restore",
        "core/src/search.cpp",
        "if (context_swapped_) swap_context();",
        "if (context_swapped_) {}",
        ("tests/test_uci_extensions.py",),
        "a styled engine keeps playing with the analysis table after a coaching command",
    ),
    Mutant(
        "motif-fork-targets",
        "core/src/motifs.cpp",
        "if (t.size() < 2 || !confirms(k, 200)) return;",
        "if (t.empty() || !confirms(k, 200)) return;",
        (UNIT,),
        "an attack on a single target counts as a fork",
    ),
    Mutant(
        "motif-fork-forced",
        "core/src/motifs.cpp",
        "taken ? forced && has_step(k + 2)",
        "taken ? has_step(k + 2)",
        (UNIT,),
        "a sacrifice taken by a cheaper piece and taken back counts as a fork",
    ),
    Mutant(
        "motif-discovered-exploited",
        "core/src/motifs.cpp",
        "if (attack.empty() && exploited) attack",
        "if (attack.empty()) attack",
        (UNIT,),
        "an uncovered attack that wins nothing on its own counts as a discovered attack",
    ),
    Mutant(
        "motif-pin-exploited",
        "core/src/motifs.cpp",
        "std::find(before.begin(), before.end(), p) == before.end() && captured_soon(k, p.pinned)",
        "std::find(before.begin(), before.end(), p) == before.end()",
        (UNIT,),
        "a new pin counts although the pinned piece is never won",
    ),
    Mutant(
        "motif-confirmation",
        "core/src/motifs.cpp",
        "return balance(final_, s) - balance(steps_[k].before, s) >= t;",
        "return balance(final_, s) - balance(steps_[k].before, s) >= 0;",
        (UNIT,),
        "a motif is reported although the line wins nothing",
    ),
    Mutant(
        "motif-hanging-first-move",
        "core/src/motifs.cpp",
        "        if (k > 1) return;",
        "",
        (UNIT,),
        "a piece won by the attacker's own fork or skewer counts as hanging",
    ),
    Mutant(
        "motif-back-rank-occupied",
        "core/src/motifs.cpp",
        "                blocked = own;",
        "                blocked = own || defended(b, st.side, sq);",
        (UNIT,),
        "a mate on the back rank with a free but attacked escape square counts as a back-rank mate",
    ),
    Mutant(
        "motif-played-line",
        "core/src/analysis.cpp",
        "    a.played_motifs = a.is_best ? a.best_motifs : detect_motifs(root, a.played_moves);",
        "    a.played_motifs = a.best_motifs;",
        ("tests/test_motifs.py",),
        "analyze_move reports the best line's motifs for the played line",
    ),
    Mutant(
        "coach-tactic-first",
        "regence_sdk/coach_interpreter.py",
        "        if tactics and not _mate_involved(best, played) and not tablebase_throws_away(raw.tablebase):",
        "        if False:",
        ("tests/test_coach_tactics.py",),
        "the summary names an evaluation domain instead of the tactic",
    ),
    Mutant(
        "coach-missed-own-motif",
        "regence_sdk/coach_interpreter.py",
        "lambda m: m.side == mover and (m.ply in (0, 2)",
        "lambda m: m.side != mover and (m.ply in (0, 2)",
        ("tests/test_coach_tactics.py",),
        "a motif of the opponent in the best line is called a missed chance",
    ),
    Mutant(
        "coach-threat-reply",
        "regence_sdk/coach_interpreter.py",
        "or reply != t.move:",
        "or reply == t.move:",
        ("tests/test_coach_tactics.py",),
        "a threat the played move met is reported as ignored, an ignored one is not",
    ),
    Mutant(
        "threat-null-move",
        "core/src/analysis.cpp",
        "        a.threat_root.makeNullMove();",
        "",
        (UNIT, "tests/test_motifs.py"),
        "the threat search runs for the mover instead of the opponent",
    ),
    Mutant(
        "motif-deflection-king-mate",
        "core/src/motifs.cpp",
        "        if (!next.capture && (reply.moved == PieceType::KING || !checkmated(next.after))) return;",
        "        if (!next.capture && !checkmated(next.after)) return;",
        (UNIT,),
        "a check that drives the king aside before a quiet mate counts as a deflection",
    ),
    Mutant(
        "motif-pinned-pawn-defender",
        "core/src/motifs.cpp",
        "            for (const Pin& p : all) {",
        "            for (const Pin& p : now) {",
        (UNIT,),
        "a pinned pawn that cannot take is not seen as a pin",
    ),
    Mutant(
        "motif-trapped-new-attack",
        "core/src/motifs.cpp",
        "            if (st.before.at(Square(x)) == st.after.at(Square(x)) && defended(st.before, s, x))",
        "            if (false)",
        (UNIT,),
        "a piece that was already attacked counts as trapped by the next move",
    ),
    Mutant(
        "motif-removal-with-check",
        "core/src/motifs.cpp",
        "        if (st.moved == PieceType::KING || st.captured == PieceType::PAWN || st.after.inCheck()) return;",
        "        if (st.moved == PieceType::KING || st.captured == PieceType::PAWN) return;",
        (UNIT,),
        "a capture with check counts as removing a defender",
    ),
    Mutant(
        "motif-intermezzo-take-back-possible",
        "core/src/motifs.cpp",
        "        if (!could_take_back) return;",
        "",
        (UNIT,),
        "an in-between move counts although S could not take back at once",
    ),
    Mutant(
        "motif-intermezzo-quiet-check-taken",
        "core/src/motifs.cpp",
        "        if (!st.capture && has_step(2) && steps_[2].capture && steps_[2].captured_sq == st.dest) return;",
        "",
        (UNIT,),
        "a quiet check that E takes (a deflection) counts as an intermezzo",
    ),
    Mutant(
        "motif-x-ray-between",
        "core/src/motifs.cpp",
        "        if (!between(next.from, c, reply.from)) return;",
        "",
        (UNIT,),
        "any recapture by a slider counts as an x-ray",
    ),
    Mutant(
        "motif-overloaded-sacrifice",
        "core/src/motifs.cpp",
        "        if (!st.capture || !has_step(k + 2) || value_of(st.moved) <= value_of(st.captured)) return;",
        "        if (!st.capture || !has_step(k + 2)) return;",
        (UNIT,),
        "a plain trade counts as exploiting an overloaded defender",
    ),
    Mutant(
        "coach-specific-check-first",
        "regence_sdk/coach_interpreter.py",
        '_SPECIFIC_FIRST = ("double_check", "discovered_check", "overloaded_defender")',
        "_SPECIFIC_FIRST: tuple[str, ...] = ()",
        ("tests/test_coach_tactics.py",),
        "a double check is named as a plain discovered attack",
    ),
    Mutant(
        "profile-min-errors",
        "regence_sdk/profile.py",
        "MIN_WEAKNESS_ERRORS = 2",
        "MIN_WEAKNESS_ERRORS = 1",
        ("tests/test_profile.py",),
        "a cause that occurred once is reported as a main weakness",
    ),
    Mutant(
        "training-wrong-resets",
        "regence_sdk/training.py",
        "        interval = INTERVALS[0]",
        "        interval = max(current, INTERVALS[0])",
        ("tests/test_training.py",),
        "a wrong answer keeps the exercise in its box instead of starting again",
    ),
    Mutant(
        "lichess-rate-limit-wait",
        "regence_sdk/lichess.py",
        "            if e.code == 429 and attempt == 0:",
        "            if e.code == 429 and attempt < 0:",
        ("tests/test_lichess.py",),
        "a rate-limited request fails at once instead of waiting a minute and retrying",
    ),
)


def check_catalogue(mutants: Sequence[Mutant], root: Path = ROOT) -> None:
    """Every mutant's text occurs exactly once in its file, ids are unique, checks exist."""
    problems: list[str] = []
    seen: set[str] = set()
    for m in mutants:
        if m.id in seen:
            problems.append(f"{m.id}: duplicate id")
        seen.add(m.id)
        path = root / m.file
        if not path.is_file():
            problems.append(f"{m.id}: {m.file} does not exist")
            continue
        count = path.read_text(encoding="utf-8").count(m.old)
        if count != 1:
            problems.append(f"{m.id}: the text to replace occurs {count} times in {m.file}")
        if m.old == m.new:
            problems.append(f"{m.id}: the mutant does not change the text")
        if not m.checks:
            problems.append(f"{m.id}: no check")
        for c in m.checks:
            if c != UNIT and not (root / c.split("::")[0]).is_file():
                problems.append(f"{m.id}: check {c} does not exist")
    if problems:
        raise CatalogueError(problems)


def drop_bytecode(path: Path) -> None:
    """Removes the cached bytecode of a Python source.

    CPython trusts a .pyc whose recorded source size and mtime (whole seconds) match. A mutant of the same length
    written and restored within one second would otherwise run as stale bytecode: the mutant's code after the
    restore, or the original code while the mutant is in place.
    """
    if path.suffix == ".py":
        Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)


class Applied:
    """Context manager: the mutant is in the file while inside, the original bytes are back afterwards."""

    def __init__(self, mutant: Mutant, root: Path = ROOT) -> None:
        self.path = root / mutant.file
        self.mutant = mutant
        self.original = b""

    def __enter__(self) -> Applied:
        self.original = self.path.read_bytes()
        text = self.original.decode("utf-8")
        if text.count(self.mutant.old) != 1:
            raise CatalogueError([f"{self.mutant.id}: the text to replace does not occur exactly once"])
        self.path.write_bytes(text.replace(self.mutant.old, self.mutant.new).encode("utf-8"))
        drop_bytecode(self.path)
        return self

    def __exit__(self, *exc: object) -> None:
        self.path.write_bytes(self.original)
        drop_bytecode(self.path)


def check_commands(mutant: Mutant, build_dir: Path) -> list[list[str]]:
    """The commands whose failure kills the mutant (a C++ mutant first rebuilds the engine and the unit tests)."""
    commands: list[list[str]] = []
    if mutant.is_cpp:
        commands.append(["cmake", "--build", str(build_dir)])
    if UNIT in mutant.checks:
        exe = "regence_unit.exe" if sys.platform == "win32" else "regence_unit"
        commands.append([str(build_dir / "bin" / exe)])
    tests = [c for c in mutant.checks if c != UNIT]
    if tests:
        commands.append([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *tests])
    return commands


def run_mutant(mutant: Mutant, build_dir: Path, timeout_s: float, root: Path = ROOT) -> Outcome:
    started = time.monotonic()
    with Applied(mutant, root):
        for command in check_commands(mutant, build_dir):
            remaining = max(1.0, timeout_s - (time.monotonic() - started))
            try:
                proc = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=remaining, check=False)
            except subprocess.TimeoutExpired:
                return Outcome(mutant, True, time.monotonic() - started, f"timeout in {' '.join(command[:2])}")
            if proc.returncode != 0:
                if command[0] == "cmake":
                    what = "does not compile"
                elif command[0] == sys.executable:
                    what = "pytest failed"
                else:
                    what = f"{Path(command[0]).stem} failed"
                return Outcome(mutant, True, time.monotonic() - started, what)
    return Outcome(mutant, False, time.monotonic() - started, "every check passed")


def report(outcomes: Sequence[Outcome]) -> str:
    killed = sum(o.killed for o in outcomes)
    lines = [
        f"# Mutation testing: {killed} of {len(outcomes)} mutants killed",
        "",
        "| Mutant | File | Result | Time | Detail |",
        "|---|---|---|---|---|",
    ]
    for o in outcomes:
        result = "killed" if o.killed else "**survived**"
        lines.append(f"| `{o.mutant.id}` | `{o.mutant.file}` | {result} | {o.seconds:.0f} s | {o.detail} |")
    survivors = [o for o in outcomes if not o.killed]
    if survivors:
        lines += ["", "Survivors: a test should fail for each of these changes.", ""]
        lines += [f"- `{o.mutant.id}`: {o.mutant.why}" for o in survivors]
    return "\n".join(lines) + "\n"


def select(mutants: Sequence[Mutant], only: Sequence[str]) -> list[Mutant]:
    if not only:
        return list(mutants)
    by_id = {m.id: m for m in mutants}
    unknown = [i for i in only if i not in by_id]
    if unknown:
        raise CatalogueError([f"unknown mutant {i}" for i in unknown])
    return [by_id[i] for i in only]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools.mutate", description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="print the catalogue")
    sub.add_parser("check", help="check that every mutant applies to the current tree")
    run = sub.add_parser("run", help="apply each mutant, run its checks, report")
    run.add_argument("--only", nargs="+", default=[], metavar="ID")
    run.add_argument("--build-dir", type=Path, default=ROOT / "build")
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="seconds per mutant")
    run.add_argument("--report", type=Path, help="write the Markdown report here")
    args = parser.parse_args(argv)

    try:
        check_catalogue(MUTANTS)
        if args.command == "list":
            for m in MUTANTS:
                print(f"{m.id:24} {m.file:36} {m.why}")
            return 0
        if args.command == "check":
            print(f"catalogue ok: {len(MUTANTS)} mutants apply to the tree")
            return 0
        outcomes: list[Outcome] = []
        for m in select(MUTANTS, args.only):
            outcome = run_mutant(m, args.build_dir, args.timeout)
            print(f"{m.id}: {'killed' if outcome.killed else 'SURVIVED'} ({outcome.seconds:.0f} s, {outcome.detail})")
            outcomes.append(outcome)
        if any(o.mutant.is_cpp for o in outcomes):  # leave the build matching the restored sources
            subprocess.run(["cmake", "--build", str(args.build_dir)], cwd=ROOT, capture_output=True, check=False)
        text = report(outcomes)
        if args.report:
            args.report.write_text(text, encoding="utf-8")
        print(text)
        return 0 if all(o.killed for o in outcomes) else 1
    except CatalogueError as e:
        print(f"tools.mutate: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
