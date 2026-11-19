"""GUI-style game runner for UCI compliance under real clocks, with pondering (TODO.md M8).

fastchess does not ponder, so this referee plays the role of a GUI itself:

- each engine gets `go wtime/btime/winc/binc [movestogo]` and its clock is charged with the wall time from
  `go` (or from `ponderhit`) to `bestmove`; a clock below zero is a time loss;
- with pondering on, after `bestmove X ponder Y` the engine immediately starts `go ponder` on the position
  after X Y; when the opponent plays Y it gets `ponderhit`, otherwise `stop` (its answer is discarded) and a
  normal `go`;
- every move is checked against the legal moves of a separate referee engine (`divide 1`); games end by
  mate, stalemate, threefold repetition, the fifty-move rule or a 300-ply cap.

    uv run python -m tools.gui_games --engine build/bin/regence_engine.exe --games 500 [--ponder both|none|mixed]
                                     [--concurrency N] [--book openings.epd] [--out summary.json]
"""

from __future__ import annotations

import argparse
import json
import queue
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

if sys.platform == "win32":
    NO_WINDOW_FLAGS = subprocess.CREATE_NO_WINDOW
else:
    NO_WINDOW_FLAGS = 0

MAX_PLIES = 300
GRACE_S = 5.0  # extra wait before declaring an engine unresponsive (on top of its clock)


class EngineFailure(RuntimeError):
    """An engine stopped answering or printed an error line during a game."""


class Engine:
    def __init__(self, path: Path, name: str, options: dict[str, str]) -> None:
        self.name = name
        flags = NO_WINDOW_FLAGS
        self.proc = subprocess.Popen(
            [str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            creationflags=flags,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.send("uci")
        self.expect("uciok", 10.0)
        for k, v in options.items():
            self.send(f"setoption name {k} value {v}")
        self.sync()

    def _pump(self) -> None:
        assert self.proc.stdout is not None  # stdout=PIPE
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\r\n"))
        self.lines.put(None)

    def send(self, line: str) -> None:
        assert self.proc.stdin is not None  # stdin=PIPE
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def expect(self, prefix: str, wait_s: float) -> str:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                line = self.lines.get(timeout=max(0.001, deadline - time.monotonic()))
            except queue.Empty as e:
                raise EngineFailure(f"{self.name}: no '{prefix}' within {wait_s:.1f}s") from e
            if line is None:
                raise EngineFailure(f"{self.name}: engine exited")
            if line.startswith("error "):
                raise EngineFailure(f"{self.name}: {line}")
            if line.startswith(prefix):
                return line

    def sync(self) -> None:
        self.send("isready")
        self.expect("readyok", 10.0)

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.send("quit")
                self.proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()


class Referee:
    """Legal moves and positions from a separate engine instance."""

    def __init__(self, path: Path) -> None:
        self.engine = Engine(path, "referee", {})

    def state(self, start_fen: str, moves: list[str]) -> tuple[str, list[str]]:
        cmd = f"position fen {start_fen}" + (" moves " + " ".join(moves) if moves else "")
        self.engine.send(cmd)
        self.engine.send("d")
        fen = self.engine.expect("fen ", 10.0)[len("fen ") :]
        self.engine.send("divide 1")
        payload = json.loads(self.engine.expect("divide ", 10.0)[len("divide ") :])
        return fen, list(payload["moves"])


@dataclass
class Side:
    engine: Engine
    ponder: bool
    clock_ms: float
    pondering_on: str | None = None  # expected opponent move while a ponder search runs
    ponder_moves: list[str] = field(default_factory=list)  # moves of the ponder position


@dataclass
class Totals:
    games: int = 0
    results: Counter[str] = field(default_factory=Counter)
    time_losses: int = 0
    illegal_moves: int = 0
    failures: list[str] = field(default_factory=list)
    ponderhits: int = 0
    ponder_misses: int = 0
    moves: int = 0
    min_clock_left_ms: float = float("inf")


def _go_args(white_ms: float, black_ms: float, inc_ms: int, movestogo: int | None) -> str:
    args = f"wtime {max(1, int(white_ms))} btime {max(1, int(black_ms))} winc {inc_ms} binc {inc_ms}"
    return args + (f" movestogo {movestogo}" if movestogo else "")


def play_game(
    white: Side, black: Side, referee: Referee, start_fen: str, inc_ms: int, period_moves: int | None, t: Totals
) -> str:
    moves: list[str] = []
    seen: Counter[str] = Counter()
    sides = (white, black)
    base_ms = (white.clock_ms, black.clock_ms)
    for s in sides:
        s.engine.send("ucinewgame")
        s.engine.sync()
    for ply in range(MAX_PLIES):
        fen, legal = referee.state(start_fen, moves)
        key = " ".join(fen.split()[:4])
        seen[key] += 1
        if not legal:
            in_check = "mate" if _in_check(referee, start_fen, moves) else "stalemate"
            if in_check == "mate":
                return "0-1" if ply % 2 == 0 else "1-0"
            return "1/2-1/2"
        if seen[key] >= 3 or int(fen.split()[4]) >= 100:
            return "1/2-1/2"
        me = sides[ply % 2]
        movestogo = None
        if period_moves:
            movestogo = period_moves - (ply // 2) % period_moves
        go = _go_args(white.clock_ms, black.clock_ms, inc_ms, movestogo)
        position = f"position fen {start_fen}" + (" moves " + " ".join(moves) if moves else "")

        if me.pondering_on is not None:
            if moves and moves[-1] == me.pondering_on:
                t0 = time.monotonic()
                me.engine.send("ponderhit")
                t.ponderhits += 1
            else:
                me.engine.send("stop")
                me.engine.expect("bestmove", GRACE_S)  # answer to the abandoned ponder search
                t.ponder_misses += 1
                me.engine.send(position)
                t0 = time.monotonic()
                me.engine.send("go " + go)
            me.pondering_on = None
        else:
            me.engine.send(position)
            t0 = time.monotonic()
            me.engine.send("go " + go)

        line = me.engine.expect("bestmove", me.clock_ms / 1000.0 + GRACE_S)
        used_ms = (time.monotonic() - t0) * 1000.0
        me.clock_ms -= used_ms
        t.min_clock_left_ms = min(t.min_clock_left_ms, me.clock_ms)
        if me.clock_ms < 0:
            t.time_losses += 1
            t.failures.append(f"{me.engine.name} lost on time at ply {ply} ({me.clock_ms:.0f} ms)")
            return "0-1" if ply % 2 == 0 else "1-0"
        me.clock_ms += inc_ms
        if period_moves and ply % 2 == 1 and (ply // 2 + 1) % period_moves == 0:
            white.clock_ms += base_ms[0]
            black.clock_ms += base_ms[1]
        parts = line.split()
        move = parts[1]
        if move not in legal:
            t.illegal_moves += 1
            t.failures.append(f"{me.engine.name} played illegal {move} at ply {ply}")
            return "0-1" if ply % 2 == 0 else "1-0"
        moves.append(move)
        t.moves += 1

        if me.ponder and len(parts) >= 4 and parts[2] == "ponder":
            expected = parts[3]
            _, after = referee.state(start_fen, moves)
            if expected in after:
                me.ponder_moves = [*moves, expected]
                me.engine.send(f"position fen {start_fen} moves " + " ".join(me.ponder_moves))
                # The clocks a GUI would send: the opponent's after it plays, ours as now.
                me.engine.send("go ponder " + _go_args(white.clock_ms, black.clock_ms, inc_ms, movestogo))
                me.pondering_on = expected
    return "1/2-1/2"


def _in_check(referee: Referee, start_fen: str, moves: list[str]) -> bool:
    # With no legal move: mate if the side to move is attacked. Ask the referee whether a null-move
    # position would let the opponent capture the king, via the engine's own validation: a FEN with the
    # side to move flipped is rejected exactly when the original side to move is in check.
    fen, _ = referee.state(start_fen, moves)
    fields = fen.split()
    fields[1] = "b" if fields[1] == "w" else "w"
    fields[3] = "-"
    referee.engine.send("position fen " + " ".join(fields))
    referee.engine.send("isready")
    while True:
        line = referee.engine.lines.get(timeout=10.0)
        if line is None:
            raise EngineFailure("referee exited")
        if line.startswith("error "):
            referee.engine.expect("readyok", 10.0)
            return True
        if line == "readyok":
            return False


def _stop_pondering(side: Side) -> None:
    if side.pondering_on is not None:
        side.engine.send("stop")
        side.engine.expect("bestmove", GRACE_S)
        side.pondering_on = None


# Clock schedule, cycled per game: (base ms, increment ms, moves per period or None).
CONTROLS = [(2000, 20, None), (3000, 0, 20), (1000, 50, None), (4000, 0, 40)]


def _worker(
    path: Path, jobs: queue.Queue[int], openings: list[str], ponder: str, t: Totals, lock: threading.Lock
) -> None:
    options = {"Hash": "16", "Ponder": "true", "Move Overhead": "30"}
    referee = Referee(path)
    a = Engine(path, "A", options)
    b = Engine(path, "B", options)
    try:
        while True:
            try:
                g = jobs.get_nowait()
            except queue.Empty:
                return
            base, inc, period = CONTROLS[g % len(CONTROLS)]
            ponder_a = ponder == "both" or (ponder == "mixed" and g % 4 in (0, 1))
            ponder_b = ponder == "both" or (ponder == "mixed" and g % 4 in (0, 2))
            sa, sb = Side(a, ponder_a, base), Side(b, ponder_b, base)
            white, black = (sa, sb) if g % 2 == 0 else (sb, sa)
            fen = openings[(g // 2) % len(openings)]
            local = Totals()
            try:
                result = play_game(white, black, referee, fen, inc, period, local)
                _stop_pondering(sa)
                _stop_pondering(sb)
            except EngineFailure as e:
                local.failures.append(f"game {g}: {e}")
                result = "*"
            with lock:
                t.games += 1
                t.results[result] += 1
                t.moves += local.moves
                t.ponderhits += local.ponderhits
                t.ponder_misses += local.ponder_misses
                t.time_losses += local.time_losses
                t.illegal_moves += local.illegal_moves
                t.failures += [f"game {g}: {f}" for f in local.failures]
                t.min_clock_left_ms = min(t.min_clock_left_ms, local.min_clock_left_ms)
                if t.games % 25 == 0:
                    print(
                        f"{t.games} games, {t.moves} moves, ponderhits {t.ponderhits}, misses {t.ponder_misses}, "
                        f"time losses {t.time_losses}, illegal {t.illegal_moves}, failures {len(t.failures)}",
                        flush=True,
                    )
            if result == "*":
                # Fresh engines after a failure, so one broken game cannot poison the rest.
                for eng in (a, b, referee.engine):
                    eng.close()
                referee, a, b = Referee(path), Engine(path, "A", options), Engine(path, "B", options)
    finally:
        for eng in (a, b, referee.engine):
            eng.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--games", type=int, default=500)
    parser.add_argument("--ponder", choices=["both", "none", "mixed"], default="mixed")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--book", type=Path, help="EPD file; one opening per game pair (default: startpos)")
    parser.add_argument("--out", type=Path, help="write the JSON summary here")
    args = parser.parse_args(argv)

    openings = ["rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"]
    if args.book:
        lines = [ln.strip() for ln in args.book.read_text(encoding="utf-8").splitlines() if ln.strip()]
        openings = [" ".join(ln.split()[:4]) + " 0 1" for ln in lines[: args.games]]

    jobs: queue.Queue[int] = queue.Queue()
    for g in range(args.games):
        jobs.put(g)
    totals = Totals()
    lock = threading.Lock()
    started = time.monotonic()
    workers = [
        threading.Thread(target=_worker, args=(args.engine, jobs, openings, args.ponder, totals, lock))
        for _ in range(args.concurrency)
    ]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    summary = {
        "games": totals.games,
        "results": dict(totals.results),
        "moves": totals.moves,
        "ponderhits": totals.ponderhits,
        "ponder_misses": totals.ponder_misses,
        "time_losses": totals.time_losses,
        "illegal_moves": totals.illegal_moves,
        "failures": totals.failures,
        "min_clock_left_ms": round(totals.min_clock_left_ms, 1),
        "controls": CONTROLS,
        "minutes": round((time.monotonic() - started) / 60.0, 1),
    }
    text = json.dumps(summary, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    ok = totals.games == args.games and totals.time_losses == 0 and totals.illegal_moves == 0 and not totals.failures
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
