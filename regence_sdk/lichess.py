"""A player's games from the public Lichess API (ARCHITECTURE.md §7, M18).

Standard library only, no token and nothing stored: one GET request for the player's latest games as PGN, with
the clocks the player profile uses. That request is the only data that leaves the machine.
"""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

API = "https://lichess.org/api/games/user/"
USER_AGENT = "regence-coach"
RATE_LIMIT_WAIT_S = 60.0  # the API asks clients to wait a full minute after a 429
_USERNAME = re.compile(r"^[A-Za-z0-9_-]{2,30}$")


class LichessError(RuntimeError):
    """The Lichess API refused or failed the request."""


def games_url(username: str, max_games: int = 20, *, rated_only: bool = True, perf: str | None = None) -> str:
    """The API URL of the player's latest `max_games` games."""
    if not _USERNAME.match(username):
        raise LichessError(f"not a Lichess username: {username!r}")
    if max_games < 1:
        raise LichessError("max_games must be at least 1")
    query: dict[str, str] = {
        "max": str(max_games),
        "clocks": "true",
        "evals": "false",
        "opening": "false",
    }
    if rated_only:
        query["rated"] = "true"
    if perf:
        query["perfType"] = perf
    return API + urllib.parse.quote(username) + "?" + urllib.parse.urlencode(query)


def fetch_games(
    username: str,
    max_games: int = 20,
    *,
    rated_only: bool = True,
    perf: str | None = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
    timeout_s: float = 60.0,
) -> str:
    """The player's latest games as PGN text. `opener` and `sleep` are replaceable for tests."""
    request = urllib.request.Request(
        games_url(username, max_games, rated_only=rated_only, perf=perf),
        headers={"Accept": "application/x-chess-pgn", "User-Agent": USER_AGENT},
    )
    for attempt in range(2):
        try:
            with opener(request, timeout=timeout_s) as response:
                data: bytes = response.read()
                return data.decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise LichessError(f"no such player: {username}") from e
            if e.code == 429 and attempt == 0:
                sleep(RATE_LIMIT_WAIT_S)
                continue
            raise LichessError(f"Lichess answered HTTP {e.code} for {username}") from e
        except urllib.error.URLError as e:
            raise LichessError(f"cannot reach Lichess: {e.reason}") from e
    raise LichessError(f"Lichess rate limit for {username}: try again later")
