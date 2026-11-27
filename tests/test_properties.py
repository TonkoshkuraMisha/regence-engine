"""Property-based tests (Hypothesis): invariants that must hold for every input, not only for the chosen examples.

- FEN mirroring is an involution; the engine's evaluation is colour-symmetric on random reachable positions;
- moves survive UCI -> SAN -> UCI through `replay`, and games survive `write_pgn` -> `parse_pgn`;
- the bot sampler: probabilities sum to 1, never favour a worse candidate, respect the blunder cap; the inverse CDF
  is monotone in u; the SDK and the engine draw the same candidate for the same seed.

The default profile is derandomized (same examples every run); `HYPOTHESIS_PROFILE=nightly` runs 2,000 new
examples per property (tests/conftest.py).
"""

from __future__ import annotations

import json
import math
import queue
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import IO

import pytest
from hypothesis import given
from hypothesis import strategies as st

from regence_sdk.bot_selector import SplitMix64, boltzmann_probabilities, boltzmann_weights, sample_index
from regence_sdk.engine_client import NO_WINDOW_FLAGS
from regence_sdk.fen import mirror_fen
from regence_sdk.pgn import PgnGame, PgnMove, parse_pgn, write_pgn

READ_TIMEOUT_S = 30.0


class SyncEngine:
    """Blocking line access to one engine process for property tests (Hypothesis drives sync functions)."""

    def __init__(self, path: Path) -> None:
        self.proc = subprocess.Popen(
            [str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=NO_WINDOW_FLAGS,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        assert self.proc.stdout is not None  # created with stdout=PIPE
        threading.Thread(target=self._pump, args=(self.proc.stdout,), daemon=True).start()

    def _pump(self, out: IO[str]) -> None:
        for line in out:
            self.lines.put(line.rstrip("\r\n"))
        self.lines.put(None)

    def send(self, command: str) -> None:
        """Sends a command without waiting: `position` has no reply line."""
        assert self.proc.stdin is not None  # created with stdin=PIPE
        self.proc.stdin.write(command + "\n")
        self.proc.stdin.flush()

    def ask(self, command: str, prefix: str) -> str:
        """Sends `command` and returns the payload of the first reply line starting with `prefix` (or an error)."""
        self.send(command)
        while True:
            line = self.lines.get(timeout=READ_TIMEOUT_S)
            if line is None:
                raise EOFError(f"engine exited after {command!r}")
            if line.startswith("error "):
                raise AssertionError(f"{command!r} -> {line}")
            if line.startswith(prefix):
                return line[len(prefix) :].strip()

    def ask_json(self, command: str, keyword: str) -> dict[str, object]:
        doc = json.loads(self.ask(command, keyword + " "))
        assert isinstance(doc, dict)
        return doc

    def close(self) -> None:
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write("quit\n")
            self.proc.stdin.flush()
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait()


@pytest.fixture(scope="module")
def sync_engine(engine_path: Path) -> Iterator[SyncEngine]:
    engine = SyncEngine(engine_path)
    engine.ask("isready", "readyok")
    yield engine
    engine.close()


# ------------------------------------------------------------------------------------------ strategies


@st.composite
def placements(draw: st.DrawFn) -> str:
    """A FEN piece placement: 8 ranks of 8 squares, any pieces (not necessarily a legal position)."""
    ranks = []
    for _ in range(8):
        squares = draw(st.lists(st.sampled_from("pnbrqkPNBRQK......."), min_size=8, max_size=8))
        rank, empty = "", 0
        for sq in squares:
            if sq == ".":
                empty += 1
                continue
            if empty:
                rank, empty = rank + str(empty), 0
            rank += sq
        ranks.append(rank + (str(empty) if empty else ""))
    return "/".join(ranks)


@st.composite
def fens(draw: st.DrawFn) -> str:
    castling = "".join(c for c in "KQkq" if draw(st.booleans())) or "-"
    ep = draw(st.sampled_from(["-", *(f + r for f in "abcdefgh" for r in "36")]))
    counters = draw(st.sampled_from(["", " 0 1", " 12 40"]))
    return f"{draw(placements())} {draw(st.sampled_from('wb'))} {castling} {ep}{counters}"


def playout(engine: SyncEngine, choices: list[int]) -> list[str]:
    """UCI moves of a random game from the start position: each choice picks one legal move (until mate/stalemate)."""
    moves: list[str] = []
    for choice in choices:
        engine.send("position startpos" + (" moves " + " ".join(moves) if moves else ""))
        divided = engine.ask_json("divide 1", "divide")["moves"]
        assert isinstance(divided, dict)
        legal = sorted(divided)
        if not legal:
            break
        moves.append(legal[choice % len(legal)])
    return moves


plies = st.lists(st.integers(min_value=0, max_value=10_000), min_size=0, max_size=40)


# ------------------------------------------------------------------------------------------ FEN and evaluation


@given(fens())
def test_mirror_fen_is_an_involution(fen: str) -> None:
    mirrored = mirror_fen(fen)
    assert mirror_fen(mirrored) == fen
    assert mirrored.split()[1] != fen.split()[1]
    assert sorted(mirrored.split()[0].swapcase()) == sorted(fen.split()[0])


@given(plies)
def test_evaluation_is_colour_symmetric_on_reachable_positions(sync_engine: SyncEngine, choices: list[int]) -> None:
    moves = playout(sync_engine, choices)
    sync_engine.send("position startpos" + (" moves " + " ".join(moves) if moves else ""))
    fen = sync_engine.ask("d", "fen")
    trace = sync_engine.ask_json("eval_json", "eval_json")
    sync_engine.send(f"position fen {mirror_fen(fen)}")
    mirrored = sync_engine.ask_json("eval_json", "eval_json")
    total, mirrored_total = trace["total"], mirrored["total"]
    assert isinstance(total, int)
    assert mirrored_total == -total
    assert mirrored["total_stm"] == trace["total_stm"]
    terms = trace["terms"]
    mirrored_terms = mirrored["terms"]
    assert isinstance(terms, dict)
    assert isinstance(mirrored_terms, dict)
    for name, term in terms.items():
        assert mirrored_terms[name]["cp"] == -term["cp"], name


# ------------------------------------------------------------------------------------------ moves and PGN


@given(plies)
def test_moves_survive_uci_san_uci(sync_engine: SyncEngine, choices: list[int]) -> None:
    moves = playout(sync_engine, choices)
    by_uci = sync_engine.ask_json("replay startpos moves " + " ".join(moves), "replay")
    plies_uci = by_uci["plies"]
    assert isinstance(plies_uci, list)
    sans = [p["san"] for p in plies_uci]
    by_san = sync_engine.ask_json("replay startpos moves " + " ".join(sans), "replay")
    assert by_san == by_uci
    assert [p["uci"] for p in plies_uci] == moves


# Comment words: letters, digits, punctuation and symbols only. Whitespace (also U+0085, which str.split treats as
# a separator) is normalised by the reader, and "}" would end the comment.
_word = st.text(
    alphabet=st.characters(categories=("L", "N", "P", "S"), max_codepoint=0x24F, exclude_characters="{}"), min_size=1
)
_comment = st.lists(_word, min_size=1, max_size=6).map(" ".join)
_tag_value = st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=0x24F, exclude_characters="\n\r"))
_tag_key = st.from_regex(r"[A-Za-z0-9_]{1,12}", fullmatch=True).filter(lambda k: k != "Result")
_san = st.sampled_from(
    ["e4", "exd5", "Nf3", "Nbd2", "R1e2", "Qh4xe1", "O-O", "O-O-O", "0-0", "0-0-0", "e8=Q", "exd8=N", "Kh1"]
)


@st.composite
def games(draw: st.DrawFn) -> PgnGame:
    moves = draw(
        st.lists(
            st.builds(
                PgnMove,
                san=_san,
                nags=st.lists(st.integers(min_value=0, max_value=255), max_size=2).map(tuple),
                comments=st.lists(_comment, max_size=2).map(tuple),
            ),
            max_size=30,
        )
    )
    tags = draw(st.lists(st.tuples(_tag_key, _tag_value), max_size=5))
    return PgnGame(
        tags=tuple(tags),
        comment=draw(st.none() | _comment),
        moves=tuple(moves),
        result=draw(st.sampled_from(["1-0", "0-1", "1/2-1/2", "*"])),
    )


@given(games())
def test_pgn_write_then_parse_gives_the_game_back(game: PgnGame) -> None:
    assert parse_pgn(write_pgn(game)) == [game]


@given(st.lists(games(), min_size=1, max_size=4))
def test_pgn_files_of_several_games(game_list: list[PgnGame]) -> None:
    assert parse_pgn("".join(write_pgn(g) for g in game_list)) == game_list


# ------------------------------------------------------------------------------------------ bot sampler

scores = st.lists(st.integers(min_value=-2000, max_value=2000), min_size=1, max_size=32)
temperatures = st.floats(min_value=0.0, max_value=1000.0)
caps = st.floats(min_value=0.0, max_value=4000.0)


@given(scores, temperatures, caps)
def test_probabilities_sum_to_one_and_respect_order_and_cap(s: list[int], t: float, cap: float) -> None:
    p = boltzmann_probabilities(s, t, cap)
    assert math.isclose(math.fsum(p), 1.0, rel_tol=1e-12)
    assert all(0.0 <= x <= 1.0 for x in p)
    best = max(s)
    assert p[s.index(best)] > 0.0  # the best candidate is never masked
    for i in range(len(s)):
        if best - s[i] > cap:
            assert p[i] == 0.0
        for j in range(len(s)):
            if s[i] > s[j]:
                assert p[i] >= p[j]


@given(scores, temperatures, caps, st.floats(min_value=0.0, max_value=1.0, exclude_max=True))
def test_sample_index_picks_a_positive_weight(s: list[int], t: float, cap: float, u: float) -> None:
    w = boltzmann_weights(s, t, cap)
    i = sample_index(w, u)
    assert 0 <= i < len(w)
    assert w[i] > 0.0


@given(
    st.lists(st.floats(min_value=0.0, max_value=1e6), min_size=1, max_size=32).filter(lambda w: any(x > 0 for x in w)),
    st.lists(st.floats(min_value=0.0, max_value=1.0, exclude_max=True), min_size=2, max_size=10),
)
def test_sample_index_is_monotone_in_u(weights: list[float], us: list[float]) -> None:
    picks = [sample_index(weights, u) for u in sorted(us)]
    assert picks == sorted(picks)


@given(st.integers(min_value=0, max_value=2**64 - 1))
def test_splitmix_is_deterministic_and_uniform_in_range(seed: int) -> None:
    a, b = SplitMix64(seed), SplitMix64(seed)
    draws = [a.uniform() for _ in range(50)]
    assert draws == [b.uniform() for _ in range(50)]
    assert all(0.0 <= u < 1.0 for u in draws)


@given(
    st.integers(min_value=0, max_value=2**64 - 1),
    st.lists(st.integers(min_value=0, max_value=1000), min_size=1, max_size=16).filter(lambda w: any(w)),
)
def test_engine_and_sdk_draw_the_same_candidates(sync_engine: SyncEngine, seed: int, weights: list[int]) -> None:
    reply = sync_engine.ask_json(
        f"bot_sample seed {seed} draws 8 weights " + " ".join(str(w) for w in weights), "bot_sample"
    )
    rng = SplitMix64(seed)
    expected = [sample_index([float(w) for w in weights], rng.uniform()) for _ in range(8)]
    draws = reply["draws"]
    assert isinstance(draws, list)
    assert [d["choice"] for d in draws] == expected
