"""Line-level engine access shared by the protocol tests (the `raw` fixture lives in conftest.py)."""

from __future__ import annotations

import asyncio


class RawEngine:
    """Line-level access to the engine, for protocol timing that the SDK client deliberately hides."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.log: list[str] = []  # every line read so far

    async def send(self, line: str) -> None:
        assert self.proc.stdin is not None  # created with stdin=PIPE
        self.proc.stdin.write((line + "\n").encode())
        await self.proc.stdin.drain()

    async def readline(self, wait_s: float) -> str:
        assert self.proc.stdout is not None  # created with stdout=PIPE
        raw = await asyncio.wait_for(self.proc.stdout.readline(), wait_s)
        if not raw:
            raise EOFError("engine closed its output")
        line = raw.decode().rstrip("\r\n")
        self.log.append(line)
        return line

    async def expect(self, prefix: str | tuple[str, ...], wait_s: float = 10.0) -> tuple[str, list[str]]:
        """Reads until a line starting with `prefix`; returns it and every line before it."""
        seen: list[str] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        while True:
            line = await self.readline(max(0.01, deadline - loop.time()))
            if line.startswith(prefix):
                return line, seen
            seen.append(line)

    async def silent_for(self, prefix: str, seconds: float) -> bool:
        """True if no line starting with `prefix` arrives within `seconds`."""
        try:
            await self.expect(prefix, seconds)
        except TimeoutError:
            return True
        return False

    async def sync(self) -> list[str]:
        await self.send("isready")
        return (await self.expect("readyok"))[1]

    async def uci(self) -> list[str]:
        await self.send("uci")
        return (await self.expect("uciok"))[1]
