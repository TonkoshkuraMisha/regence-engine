"""Lichess import (ARCHITECTURE §7, M18): the request, errors and the rate limit, with a fake network."""

from __future__ import annotations

import io
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from regence_sdk import lichess
from regence_sdk.cli import main as cli_main
from regence_sdk.lichess import LichessError, fetch_games, games_url
from regence_sdk.pgn import parse_pgn

PGN = """[Event "Rated blitz game"]
[White "someone"]
[Black "other"]
[Result "1-0"]

1. e4 { [%clk 0:03:00] } e5 { [%clk 0:03:00] } 1-0

"""


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FakeOpener:
    """Answers each request with the next item: bytes, or an HTTP status code to raise."""

    def __init__(self, *answers: bytes | int) -> None:
        self.answers = list(answers)
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> Any:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            # The headers argument wants an email.message.Message; the code under test never reads it.
            raise urllib.error.HTTPError(request.full_url, answer, "status", {}, None)  # type: ignore[arg-type]
        return FakeResponse(answer)


def test_the_request_asks_for_pgn_with_clocks_and_no_credentials() -> None:
    opener = FakeOpener(PGN.encode())
    assert fetch_games("someone", 5, perf="blitz,rapid", opener=opener) == PGN
    (request,) = opener.requests
    url = urllib.parse.urlsplit(request.full_url)
    assert (url.scheme, url.netloc, url.path) == ("https", "lichess.org", "/api/games/user/someone")
    query = dict(urllib.parse.parse_qsl(url.query))
    assert query == {
        "max": "5",
        "clocks": "true",
        "evals": "false",
        "opening": "false",
        "rated": "true",
        "perfType": "blitz,rapid",
    }
    headers = {k.lower(): v for k, v in request.header_items()}
    assert headers["accept"] == "application/x-chess-pgn"
    assert headers["user-agent"] == "regence-coach"
    assert "authorization" not in headers
    assert parse_pgn(PGN)[0].tag("White") == "someone"
    assert "rated" not in urllib.parse.urlsplit(games_url("someone", rated_only=False)).query


@pytest.mark.parametrize("name", ["", "a", "x" * 31, "bad name", "../etc", "ім’я"])
def test_usernames_are_checked_before_any_request(name: str) -> None:
    opener = FakeOpener()
    with pytest.raises(LichessError, match="not a Lichess username"):
        fetch_games(name, opener=opener)
    assert opener.requests == []


def test_errors_and_the_rate_limit() -> None:
    with pytest.raises(LichessError, match="no such player"):
        fetch_games("nobody", opener=FakeOpener(404))
    waits: list[float] = []
    assert fetch_games("someone", opener=FakeOpener(429, PGN.encode()), sleep=waits.append) == PGN
    assert waits == [lichess.RATE_LIMIT_WAIT_S]
    with pytest.raises(LichessError, match="HTTP 429"):
        fetch_games("someone", opener=FakeOpener(429, 429), sleep=waits.append)
    with pytest.raises(LichessError, match="HTTP 500"):
        fetch_games("someone", opener=FakeOpener(500))
    with pytest.raises(LichessError, match="max_games"):
        fetch_games("someone", 0, opener=FakeOpener())


def test_fetch_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[tuple[str, int, bool, str | None]] = []

    def fake(username: str, max_games: int = 20, *, rated_only: bool = True, perf: str | None = None) -> str:
        calls.append((username, max_games, rated_only, perf))
        if username == "nobody":
            raise LichessError("no such player: nobody")
        return PGN

    monkeypatch.setattr("regence_sdk.cli.fetch_games", fake)
    out = tmp_path / "games.pgn"
    assert cli_main(["fetch", "someone", "--max", "3", "--perf", "blitz", "--casual", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == PGN
    assert calls == [("someone", 3, False, "blitz")]
    assert "1 games of someone" in capsys.readouterr().err
    assert cli_main(["fetch", "nobody"]) == 4
    assert "no such player" in capsys.readouterr().err
