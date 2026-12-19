"""Windows-safe asyncio wrapper around the ``regence_engine`` executable.

The engine flushes every line (``std::unitbuf``), so reading stdout line by
line through asyncio pipes never deadlocks on Windows' buffered anonymous
pipes. All commands are serialised with an :class:`asyncio.Lock`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from .schemas import (
    TERM_NAMES,
    Analysis,
    AnalyzeMoveResult,
    BenchResult,
    BestMove,
    BookResult,
    BotProfile,
    EngineExplain,
    EvalCoeffs,
    EvalParameters,
    EvalTrace,
    InfoLine,
    MotifsResult,
    PerftResult,
    PersonalityEcho,
    ReplayResult,
)

ENGINE_PATH_ENV = "REGENCE_ENGINE_PATH"
# The human opening book shipped with the SDK (ARCHITECTURE §5.6), loaded by default when present.
BUNDLED_BOOK = Path(__file__).parent / "books" / "human.rgbook"

# Process creation flags: no console window for the engine on Windows (an `if` statement, not a
# conditional expression, so that type checkers on other platforms accept the Windows-only constant).
if sys.platform == "win32":
    NO_WINDOW_FLAGS = subprocess.CREATE_NO_WINDOW
else:
    NO_WINDOW_FLAGS = 0

# Engine defaults (ARCHITECTURE.md §6.5): the objective evaluation.
NEUTRAL_PERSONALITY: dict[str, Any] = {
    "name": "neutral",
    "weights": dict.fromkeys(TERM_NAMES, 100),
    "ks_own": 100,
    "ks_enemy": 100,
    "contempt": 0,
    "bot": {"enabled": False, "target_elo": 3200, "temperature": 10, "multipv": 6, "seed": 0},
}
PROTOCOL_VERSION = 1  # major version of the wire protocol this SDK speaks (ARCHITECTURE §6.2)
PROTOCOL_COMMAND = "protocol"
# Highest minor protocol version this SDK knows: 1 = request ids, 2 = tactical motifs, 3 = the tablebase verdict of
# analyze_move. The SDK numbers its JSON requests only when the engine reports a minor version of at least 1, so 0.2.0
# engines (no "minor") keep working; `analyze_move` replies of engines below 1.2 have no motifs and below 1.3 no
# tablebase field (AnalyzeMoveResult.motifs / .tablebase are None).
PROTOCOL_MINOR = 3
_BINARY_NAME = "regence_engine.exe" if sys.platform == "win32" else "regence_engine"
BUNDLED_ENGINE = Path(__file__).parent / "bin" / _BINARY_NAME  # present in the platform wheels (tools/wheel.py)


class EngineError(RuntimeError):
    """The engine process failed, exited, or timed out."""


class EngineCommandError(EngineError):
    """The engine rejected a command with an ``error {...}`` line."""

    def __init__(self, command: str, message: str) -> None:
        super().__init__(f"{command}: {message}")
        self.command = command
        self.message = message


class EngineNotFoundError(EngineError):
    """The engine binary could not be located."""


def find_engine_binary(explicit: str | os.PathLike[str] | None = None) -> Path:
    """Locates the engine: explicit path, ``$REGENCE_ENGINE_PATH``, the engine bundled in the wheel, ``build/bin``."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit))
    if env := os.environ.get(ENGINE_PATH_ENV):
        candidates.append(Path(env))
    candidates.append(BUNDLED_ENGINE)
    repo_root = Path(__file__).resolve().parent.parent
    candidates.append(repo_root / "build" / "bin" / _BINARY_NAME)
    candidates.append(Path.cwd() / "build" / "bin" / _BINARY_NAME)
    for c in candidates:
        if c.is_file():
            return c.resolve()
    raise EngineNotFoundError(
        "regence_engine binary not found. Build it with:\n"
        "  cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++\n"
        "  cmake --build build\n"
        f"or set {ENGINE_PATH_ENV}. Searched: " + ", ".join(str(c) for c in candidates)
    )


def _parse_info(line: str) -> InfoLine | None:
    """Parses a UCI ``info ... pv ...`` line; returns None for other info lines."""
    tokens = line.split()
    if "pv" not in tokens or "depth" not in tokens:
        return None
    data: dict[str, Any] = {}
    i = 1
    int_fields = {
        "depth": "depth",
        "seldepth": "seldepth",
        "multipv": "multipv",
        "nodes": "nodes",
        "nps": "nps",
        "tbhits": "tbhits",
        "time": "time_ms",
    }
    while i < len(tokens):
        tok = tokens[i]
        if tok in int_fields and i + 1 < len(tokens):
            data[int_fields[tok]] = int(tokens[i + 1])
            i += 2
        elif tok == "score" and i + 2 < len(tokens):
            kind, value = tokens[i + 1], int(tokens[i + 2])
            data["score_cp" if kind == "cp" else "mate"] = value
            i += 3
        elif tok == "pv":
            data["pv"] = tokens[i + 1 :]
            break
        else:
            i += 1
    return InfoLine(**data)


class EngineClient:
    """Async client for the Regence engine (UCI + JSON extensions)."""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        hash_mb: int = 32,
        startup_timeout: float = 15.0,
        command_timeout: float = 300.0,
        book: bool | str | os.PathLike[str] = True,
    ) -> None:
        """``book``: True loads the bundled human opening book when it exists, False none, a path that file."""
        self.path = find_engine_binary(path)
        self.book_path: Path | None = (
            Path(book) if not isinstance(book, bool) else (BUNDLED_BOOK if book and BUNDLED_BOOK.is_file() else None)
        )
        self.hash_mb = hash_mb
        self.startup_timeout = startup_timeout
        self.command_timeout = command_timeout
        self.name: str | None = None
        self.protocol_version: int | None = None
        # Minor protocol version of the engine (0 when it does not report one); >= 1: request ids (ARCHITECTURE §6).
        self.protocol_minor = 0
        self.requests_sent = 0  # the id of the last numbered request
        self._expected_id: int | None = None
        self.options: dict[str, str] = {}
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._searching = False
        # Set when a read did not complete: the pipe may hold late lines of the old request (ARCHITECTURE §7).
        self._poisoned: str | None = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> Self:
        if self._proc is not None:
            return self
        self._proc = await asyncio.create_subprocess_exec(
            str(self.path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,  # JSON lines with traces can be large
            creationflags=NO_WINDOW_FLAGS,
        )
        async with self._lock:
            await self._send("uci")
            lines = await self._read_until(lambda ln: ln == "uciok", self.startup_timeout)
            for line in lines:
                if line.startswith("id name "):
                    self.name = line[len("id name ") :]
                elif line.startswith("option name "):
                    rest = line[len("option name ") :]
                    name = rest.split(" type ", 1)[0]
                    default = rest.split(" default ", 1)[1].split(" ")[0] if " default " in rest else ""
                    self.options[name] = default
        try:
            await self._check_protocol()
        except EngineError:
            await self.quit()
            raise
        await self.set_option("Hash", self.hash_mb)
        if self.book_path is not None:
            try:
                await self.load_book(self.book_path)
            except EngineError:
                await self.quit()
                raise
        await self.is_ready()
        return self

    async def quit(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        self._poisoned = None
        try:
            if proc.returncode is None and proc.stdin is not None:
                proc.stdin.write(b"stop\nquit\n")
                await proc.stdin.drain()
                proc.stdin.close()
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except (TimeoutError, ConnectionError, OSError):
            proc.kill()
            await proc.wait()

    async def restart(self) -> Self:
        """Replaces the engine process by a fresh one with the constructor settings (hash, book).

        The way back from a poisoned client; options and personality set later are not replayed.
        """
        async with self._lock:
            await self.quit()
        return await self.start()

    async def __aenter__(self) -> Self:
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.quit()

    @property
    def pid(self) -> int | None:
        """Process id of the running engine (``None`` before ``start()``)."""
        return self._proc.pid if self._proc is not None else None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None and self._poisoned is None

    # ------------------------------------------------------------------ low-level I/O
    def _require(self) -> asyncio.subprocess.Process:
        if self._poisoned is not None:
            raise EngineError(f"engine was killed after: {self._poisoned}; call restart()")
        if self._proc is None or self._proc.returncode is not None:
            raise EngineError("engine is not running (call start() first)")
        return self._proc

    def _poison(self, reason: str) -> None:
        """The pipe is out of step: kill the engine so no late answer is ever read as a new one."""
        self._poisoned = reason
        proc = self._proc
        if proc is not None and proc.returncode is None:
            # The process may exit between the check and the kill: then there is nothing left to stop.
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    async def _send(self, line: str) -> None:
        proc = self._require()
        assert proc.stdin is not None
        proc.stdin.write((line + "\n").encode("utf-8"))
        await proc.stdin.drain()

    async def _readline(self, wait_s: float) -> str:
        proc = self._require()
        assert proc.stdout is not None
        try:
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=wait_s)
        except TimeoutError as e:
            reason = f"engine did not answer within {wait_s:.1f}s"
            self._poison(reason)
            raise EngineError(reason) from e
        except asyncio.CancelledError:
            self._poison("a command was cancelled while waiting for the engine's answer")
            raise
        if not raw:
            reason = f"engine exited unexpectedly (code {proc.returncode})"
            self._poison(reason)
            raise EngineError(reason)
        return raw.decode("utf-8", errors="replace").rstrip("\r\n")

    async def _read_until(self, done: Callable[[str], bool], wait_s: float, *, defer_errors: bool = False) -> list[str]:
        """Reads lines until ``done``. Error lines raise immediately (the error
        replaces the expected answer) or, with ``defer_errors``, once the
        synchronisation line arrives so the pipe stays in step."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        lines: list[str] = []
        pending: EngineCommandError | None = None
        while True:
            line = await self._readline(max(0.01, deadline - loop.time()))
            if line.startswith("error "):
                payload = json.loads(line[len("error ") :])
                if "id" in payload or self._expected_id is not None:
                    self._check_reply_id("error", payload.get("id"))
                err = EngineCommandError(payload.get("command", "?"), payload.get("message", ""))
                if not defer_errors:
                    raise err
                pending = pending or err
                continue
            lines.append(line)
            if done(line):
                if pending is not None:
                    raise pending
                return lines

    async def _sync_locked(self) -> None:
        await self._send("isready")
        await self._read_until(lambda ln: ln == "readyok", self.startup_timeout, defer_errors=True)

    async def _position_locked(self, fen: str | None, moves: Iterable[str] | None) -> None:
        await self._send(self._position_command(fen, moves))
        await self._sync_locked()

    async def _check_protocol(self) -> None:
        async with self._lock:
            await self._send(PROTOCOL_COMMAND)
            lines = await self._read_until(
                lambda ln: ln.startswith(("protocol ", "info string unknown command")), self.startup_timeout
            )
        if not lines[-1].startswith("protocol "):
            raise EngineError(
                f"{self.name or self.path} does not report a protocol version (too old); "
                f"this SDK expects protocol version {PROTOCOL_VERSION}"
            )
        reply = json.loads(lines[-1][len("protocol ") :])
        self.protocol_version = int(reply["version"])
        self.protocol_minor = int(reply.get("minor", 0))
        if self.protocol_version != PROTOCOL_VERSION:
            raise EngineError(
                f"{self.name or self.path} speaks protocol version {self.protocol_version}, "
                f"this SDK expects {PROTOCOL_VERSION}"
            )

    async def protocol(self) -> int:
        """The wire protocol major version the engine reports."""
        async with self._lock:
            data = await self._json_command(PROTOCOL_COMMAND, "protocol", self.startup_timeout)
        return int(data["version"])

    def _check_reply_id(self, what: str, got: object) -> None:
        """A numbered request must get its own id back; anything else means the pipe is out of step."""
        if got is None and self._expected_id is None:
            return
        if got != self._expected_id:
            reason = f"{what} id {got} does not match request id {self._expected_id}"
            self._poison(reason)
            raise EngineError(reason)

    async def _json_command(self, command: str, keyword: str, wait_s: float | None = None) -> dict[str, Any]:
        """Sends one JSON command (numbered `id <n> ...` when the engine supports request ids) and returns its reply."""
        if self.protocol_minor >= 1:
            self.requests_sent += 1
            self._expected_id = self.requests_sent
            command = f"id {self._expected_id} {command}"
        try:
            await self._send(command)
            lines = await self._read_until(lambda ln: ln.startswith(keyword + " "), wait_s or self.command_timeout)
            payload: dict[str, Any] = json.loads(lines[-1][len(keyword) + 1 :])
            if self._expected_id is not None or "id" in payload:
                self._check_reply_id("reply", payload.pop("id", None))
        finally:
            self._expected_id = None
        return payload

    # ------------------------------------------------------------------ configuration
    async def is_ready(self) -> None:
        async with self._lock:
            await self._sync_locked()

    async def new_game(self) -> None:
        async with self._lock:
            await self._send("ucinewgame")
        await self.is_ready()

    async def set_option(self, name: str, value: object) -> None:
        if isinstance(value, bool):
            value = "true" if value else "false"
        async with self._lock:
            await self._send(f"setoption name {name} value {value}")
            # isready both synchronises and surfaces any error line.
            await self._sync_locked()

    async def set_options(self, options: Mapping[str, object]) -> None:
        for name, value in options.items():
            await self.set_option(name, value)

    async def apply_profile(self, profile: BotProfile) -> PersonalityEcho:
        """Hot-swaps a bot personality into the engine (``set_personality``)."""
        return await self.set_personality(profile.to_personality())

    async def reset_profile(self) -> PersonalityEcho:
        """Restores the objective (neutral) evaluation."""
        return await self.set_personality(NEUTRAL_PERSONALITY)

    @staticmethod
    def _position_command(fen: str | None, moves: Iterable[str] | None) -> str:
        cmd = f"position fen {fen}" if fen else "position startpos"
        mv = list(moves or [])
        if mv:
            cmd += " moves " + " ".join(mv)
        return cmd

    async def set_position(self, fen: str | None = None, moves: Iterable[str] | None = None) -> None:
        async with self._lock:
            await self._position_locked(fen, moves)

    async def current_fen(self) -> str:
        async with self._lock:
            await self._send("d")
            lines = await self._read_until(lambda ln: ln.startswith("fen "), self.startup_timeout)
            return lines[-1][len("fen ") :]

    # ------------------------------------------------------------------ search
    @staticmethod
    def _limit_args(depth: int | None, movetime: int | None, nodes: int | None, multipv: int | None) -> list[str]:
        args: list[str] = []
        if depth is not None:
            args += ["depth", str(depth)]
        if movetime is not None:
            args += ["movetime", str(movetime)]
        if nodes is not None:
            args += ["nodes", str(nodes)]
        if multipv is not None:
            args += ["multipv", str(multipv)]
        return args

    async def go(
        self,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        depth: int | None = None,
        movetime: int | None = None,
        nodes: int | None = None,
        multipv: int | None = None,
        wtime: int | None = None,
        btime: int | None = None,
        winc: int | None = None,
        binc: int | None = None,
        movestogo: int | None = None,
        searchmoves: Iterable[str] | None = None,
    ) -> BestMove:
        """Runs a standard UCI search and returns the best move with its info lines."""
        args = self._limit_args(depth, movetime, nodes, multipv)
        for key, val in (("wtime", wtime), ("btime", btime), ("winc", winc), ("binc", binc), ("movestogo", movestogo)):
            if val is not None:
                args += [key, str(val)]
        if not any(k in args for k in ("depth", "movetime", "nodes", "wtime", "btime")):
            raise ValueError("go() needs a limit (depth/movetime/nodes/clock); use go_infinite() otherwise")
        sm = list(searchmoves or [])
        if sm:
            args += ["searchmoves", *sm]
        async with self._lock:
            await self._position_locked(fen, moves)
            await self._send("go " + " ".join(args))
            lines = await self._read_until(lambda ln: ln.startswith("bestmove"), self.command_timeout)
        return self._best_move(lines)

    async def go_infinite(self, fen: str | None = None, moves: Iterable[str] | None = None) -> None:
        """Starts an infinite search; finish it with :meth:`stop`."""
        await self._lock.acquire()
        try:
            await self._position_locked(fen, moves)
            await self._send("go infinite")
            self._searching = True
        except BaseException:
            self._lock.release()
            raise

    async def stop(self) -> BestMove:
        if not self._searching:
            raise EngineError("no infinite search is running")
        try:
            await self._send("stop")
            lines = await self._read_until(lambda ln: ln.startswith("bestmove"), self.command_timeout)
        finally:
            self._searching = False
            self._lock.release()
        return self._best_move(lines)

    @staticmethod
    def _best_move(lines: list[str]) -> BestMove:
        info: list[InfoLine] = []
        notes: list[str] = []
        for line in lines:
            if line.startswith("info string "):
                notes.append(line[len("info string ") :])
            elif line.startswith("info "):
                parsed = _parse_info(line)
                if parsed is not None:
                    info.append(parsed)
        parts = lines[-1].split()
        ponder = parts[3] if len(parts) >= 4 and parts[2] == "ponder" else None
        return BestMove(move=parts[1], ponder=ponder, info=info, notes=notes)

    # ------------------------------------------------------------------ JSON extensions
    async def eval_json(
        self, fen: str | None = None, moves: Iterable[str] | None = None, *, weighted: bool = False
    ) -> EvalTrace:
        """Static evaluation broken down by term.

        Objective (neutral personality) by default; with ``weighted=True`` the
        engine's current personality is applied with the side to move as the
        engine colour (ARCHITECTURE.md §3.3, §5.1).
        """
        command = "eval_json weighted" if weighted else "eval_json"
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command(command, "eval_json", self.startup_timeout)
        return EvalTrace.model_validate(data)

    async def analyse(
        self,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        depth: int | None = None,
        movetime: int | None = None,
        nodes: int | None = None,
        multipv: int = 1,
        traces: bool = False,
    ) -> Analysis:
        """MultiPV search with complexity metrics (and optional per-candidate traces)."""
        args = self._limit_args(depth, movetime, nodes, multipv)
        if traces:
            args.append("traces")
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command("analyse " + " ".join(args), "analysis")
        return Analysis.model_validate(data)

    async def explain(
        self,
        move: str,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        depth: int | None = None,
        movetime: int | None = None,
    ) -> EngineExplain:
        """Compares ``move`` with the engine's best move using the neutral evaluation."""
        args = self._limit_args(depth, movetime, None, None)
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command(" ".join(["explain", move, *args]), "explain")
        return EngineExplain.model_validate(data)

    async def analyze_move(
        self,
        move: str,
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        depth: int | None = None,
        movetime: int | None = None,
        multipv: int = 1,
    ) -> AnalyzeMoveResult:
        """Coaching analysis of ``move``: best vs played lines, quiet-leaf traces and ``delta_trace``.

        Always objective (neutral personality); the engine's personality is left unchanged.
        """
        args = ["move", move]
        if depth is not None:
            args += ["depth", str(depth)]
        if movetime is not None:
            args += ["movetime", str(movetime)]
        args += ["multipv", str(multipv)]
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command("analyze_move " + " ".join(args), "analyze_move")
        return AnalyzeMoveResult.model_validate(data)

    async def set_personality(self, update: Mapping[str, Any] | PersonalityEcho | str) -> PersonalityEcho:
        """Hot-swaps the personality (partial update) and returns the full effective personality.

        ``update`` is a mapping in the ``set_personality`` schema, a :class:`PersonalityEcho`, or
        already-serialised JSON text. ``{}`` just reads the current personality.
        """
        if isinstance(update, PersonalityEcho):
            text = update.model_dump_json()
        elif isinstance(update, str):
            text = update
        else:
            text = json.dumps(dict(update), separators=(",", ":"), ensure_ascii=False)
        if "\n" in text or "\r" in text:
            raise ValueError("personality JSON must fit on one line")
        async with self._lock:
            data = await self._json_command("set_personality json " + text, "personality", self.startup_timeout)
        return PersonalityEcho.model_validate(data)

    async def eval_params(self) -> EvalParameters:
        """The active tunable evaluation parameters (ARCHITECTURE.md §10.2)."""
        async with self._lock:
            data = await self._json_command("eval_params", "eval_params")
        return EvalParameters.model_validate(data)

    async def set_eval_param(self, index: int, mg: int, eg: int) -> EvalParameters:
        """Changes one parameter; the engine forgets every cached score. A tuning and test command."""
        async with self._lock:
            data = await self._json_command(f"eval_params set {index} {mg} {eg}", "eval_params")
        return EvalParameters.model_validate(data)

    async def reset_eval_params(self) -> EvalParameters:
        async with self._lock:
            data = await self._json_command("eval_params reset", "eval_params")
        return EvalParameters.model_validate(data)

    async def eval_coeffs(self, fen: str | None = None, moves: Iterable[str] | None = None) -> EvalCoeffs:
        """Coefficients of every parameter in the neutral evaluation of the position."""
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command("eval_coeffs", "eval_coeffs")
        return EvalCoeffs.model_validate(data)

    async def replay(self, moves: Iterable[str], fen: str | None = None, *, quiet: bool = False) -> ReplayResult:
        """Positions of a game from ``fen`` (the start position when None); moves in SAN or UCI.

        ``quiet`` adds the quiet-position flag to every ply (one quiescence search each). The engine's current
        position is left unchanged. An illegal or ambiguous move raises :class:`EngineCommandError` naming its
        ply (counted from 1).
        """
        start = f"fen {fen}" if fen else "startpos"
        tokens = list(moves)
        command = "replay " + ("quiet " if quiet else "") + start + (" moves " + " ".join(tokens) if tokens else "")
        async with self._lock:
            data = await self._json_command(command, "replay")
        return ReplayResult.model_validate(data)

    async def motifs(
        self,
        line: Iterable[str],
        fen: str | None = None,
        moves: Iterable[str] | None = None,
        *,
        quiet: bool = False,
    ) -> MotifsResult:
        """Tactical motifs of ``line`` (UCI or SAN) played from the position ``fen`` + ``moves`` (ARCHITECTURE §6.7).

        ``quiet`` continues the line by the quiescence search to a quiet leaf, as ``analyze_move`` does. An illegal
        move raises :class:`EngineCommandError` naming its ply (counted from 1).
        """
        tokens = list(line)
        command = "motifs" + (" quiet" if quiet else "") + (" moves " + " ".join(tokens) if tokens else "")
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command(command, "motifs")
        return MotifsResult.model_validate(data)

    async def load_book(self, path: str | os.PathLike[str] | None) -> None:
        """Loads a human opening book file (``BookFile``); None unloads it. A bad file raises
        :class:`EngineCommandError` and leaves no book loaded."""
        await self.set_option("BookFile", "<empty>" if path is None else os.fspath(path))

    async def book(
        self, fen: str | None = None, moves: Iterable[str] | None = None, *, elo: int | None = None
    ) -> BookResult:
        """Book moves of the position for the band of ``elo`` (default: the engine's ``TargetElo``)."""
        async with self._lock:
            await self._position_locked(fen, moves)
            command = "book" if elo is None else f"book elo {elo}"
            data = await self._json_command(command, "book", self.startup_timeout)
        return BookResult.model_validate(data)

    async def see(self, move: str, fen: str | None = None, moves: Iterable[str] | None = None) -> int:
        """Static exchange evaluation of ``move`` in centipawns (mover's gain)."""
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command(f"see {move}", "see", self.startup_timeout)
        return int(data["value"])

    async def bench(self, depth: int | None = None) -> BenchResult:
        """Runs the fixed benchmark; ``nodes`` is a deterministic signature of search + evaluation."""
        command = "bench" if depth is None else f"bench depth {depth}"
        async with self._lock:
            data = await self._json_command(command, "bench")
        return BenchResult.model_validate(data)

    async def allocations(self) -> int:
        """Heap allocations performed by the engine process since it started."""
        async with self._lock:
            data = await self._json_command("allocs", "allocs", self.startup_timeout)
        return int(data["count"])

    async def perft(
        self, depth: int, fen: str | None = None, moves: Iterable[str] | None = None, *, divide: bool = False
    ) -> PerftResult:
        keyword = "divide" if divide else "perft"
        async with self._lock:
            await self._position_locked(fen, moves)
            data = await self._json_command(f"{keyword} {depth}", keyword)
        return PerftResult.model_validate(data)
