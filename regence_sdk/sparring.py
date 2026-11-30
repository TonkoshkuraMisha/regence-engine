"""Sparring (ARCHITECTURE §7, M18): a game against a bot of the player's level from a chosen start, then a review.

The bot is a ``BotProfile`` (default the ``club_1400`` preset) with ``target_elo`` set to the player's rating, played
through ``BotSelector``, so it opens from the human book of that level. The M17 human model will replace it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .bot_selector import BotSelector, load_profile
from .coach_interpreter import COACH_DEPTH, CoachInterpreter
from .coach_texts import Language
from .engine_client import EngineClient, EngineCommandError
from .pgn import CoachedGame, PgnGame, PgnMove, PgnResult, coach_game
from .schemas import BotProfile, GameOutcome, Side

__all__ = ["START_FEN", "Sparring", "SparringTurn", "board_text"]

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


@dataclass(frozen=True)
class SparringTurn:
    player_san: str
    bot_san: str | None  # None when the player's move ended the game
    outcome: GameOutcome | None


def _side_to_move(fen: str) -> Side:
    return "black" if fen.split()[1] == "b" else "white"


class Sparring:
    """One game: ``start()``, then ``play(move)`` until ``result`` is not ``*`` (or ``resign()``)."""

    def __init__(
        self,
        client: EngineClient,
        *,
        player_elo: int,
        color: Side = "white",
        fen: str | None = None,
        opening: Iterable[str] = (),
        profile: BotProfile | None = None,
        seed: int | None = None,
        language: Language = "en",
    ) -> None:
        self.client = client
        self.player_elo = player_elo
        self.color: Side = color
        self.start_fen = fen or START_FEN
        self.opening = list(opening)
        base = profile or load_profile("club_1400")
        self.profile = base.model_copy(update={"target_elo": player_elo})
        self.selector = BotSelector(self.profile, seed)
        self.language: Language = language
        self.ucis: list[str] = []
        self.sans: list[str] = []
        self.opening_plies = 0
        self.fen = self.start_fen  # the current position
        self.fen_after_opening = self.start_fen
        self.outcome: GameOutcome | None = None
        self.resigned = False

    @classmethod
    def from_exercise(
        cls,
        client: EngineClient,
        exercise: PgnGame,
        *,
        player_elo: int,
        profile: BotProfile | None = None,
        seed: int | None = None,
        language: Language = "en",
    ) -> Sparring:
        """Starts from a training exercise (§7): its FEN, with the player to move there."""
        fen = exercise.start_fen
        if fen is None:
            raise ValueError("the exercise has no FEN tag")
        color = _side_to_move(fen)
        return cls(client, player_elo=player_elo, color=color, fen=fen, profile=profile, seed=seed, language=language)

    # ------------------------------------------------------------------ state
    @property
    def ply_count(self) -> int:
        return len(self.ucis)

    @property
    def to_move(self) -> Side:
        return _side_to_move(self.fen)

    @property
    def result(self) -> PgnResult:
        if self.resigned:
            return "0-1" if self.color == "white" else "1-0"
        if self.outcome == "checkmate":
            # The side to move is mated.
            return "0-1" if self.to_move == "white" else "1-0"
        return "*" if self.outcome is None else "1/2-1/2"

    # ------------------------------------------------------------------ play
    async def _extend(self, moves: list[str]) -> None:
        """Plays `moves` (UCI or SAN) after the current ones; raises EngineCommandError and changes nothing if one is
        illegal."""
        replay = await self.client.replay([*self.ucis, *moves], fen=self.start_fen)
        new = replay.plies[len(self.ucis) :]
        self.ucis += [p.uci for p in new]
        self.sans += [p.san for p in new]
        self.fen = replay.plies[-1].fen if replay.plies else self.start_fen
        self.outcome = replay.outcome

    async def _bot_move(self) -> str:
        decision = await self.selector.choose_move(self.client, self.start_fen, self.ucis)
        await self._extend([decision.move])
        return self.sans[-1]

    async def start(self) -> None:
        """Plays the opening (checked) and, when the bot is to move, its first move."""
        await self._extend(self.opening)
        self.opening_plies = len(self.ucis)
        self.fen_after_opening = self.fen
        if self.outcome is None and self.to_move != self.color:
            await self._bot_move()

    async def play(self, move: str) -> SparringTurn:
        """The player's move (UCI or SAN), then the bot's reply unless the game is over."""
        if self.result != "*":
            raise EngineCommandError("spar", "the game is over")
        if self.to_move != self.color:
            raise EngineCommandError("spar", "it is the bot's move")
        await self._extend([move])
        player_san = self.sans[-1]
        bot_san = await self._bot_move() if self.outcome is None else None
        return SparringTurn(player_san, bot_san, self.outcome)

    def resign(self) -> None:
        """The player gives up."""
        if self.result == "*":
            self.resigned = True

    # ------------------------------------------------------------------ export and review
    def _tags(self, fen: str) -> list[tuple[str, str]]:
        elo_tag = "WhiteElo" if self.color == "white" else "BlackElo"
        names = ("Player", f"Regence {self.player_elo}")
        white, black = names if self.color == "white" else names[::-1]
        tags = [("Event", "Regence sparring"), ("White", white), ("Black", black), (elo_tag, str(self.player_elo))]
        if fen != START_FEN:
            tags += [("SetUp", "1"), ("FEN", fen)]
        return [*tags, ("Result", self.result)]

    def pgn(self) -> PgnGame:
        """The whole game from the start position."""
        return PgnGame(
            tags=tuple(self._tags(self.start_fen)),
            moves=tuple(PgnMove(san=s) for s in self.sans),
            result=self.result,
        )

    async def review(self, *, depth: int = COACH_DEPTH, multipv: int = 3) -> CoachedGame:
        """The coach on the player's moves after the opening, spoken to the player's level (§7)."""
        after = PgnGame(
            tags=tuple(self._tags(self.fen_after_opening)),
            moves=tuple(PgnMove(san=s) for s in self.sans[self.opening_plies :]),
            result=self.result,
        )
        coach = CoachInterpreter(language=self.language, player_elo=self.player_elo)
        return await coach_game(self.client, after, depth=depth, multipv=multipv, side=self.color, coach=coach)

    def annotated(self, review: CoachedGame) -> PgnGame:
        """The whole game with the review's comments and NAGs on the player's moves."""
        moves = [PgnMove(san=s) for s in self.sans]
        for i in review.plies:
            moves[self.opening_plies + i] = review.game.moves[i]
        return self.pgn().model_copy(update={"moves": tuple(moves)})


def board_text(fen: str, side: Side = "white") -> str:
    """The position as eight lines of text from `side`'s point of view (uppercase white, `.` empty)."""
    rows: list[str] = []
    for rank in fen.split()[0].split("/"):
        row = ""
        for c in rank:
            row += "." * int(c) if c.isdigit() else c
        rows.append(row)
    ranks = list(range(8, 0, -1))
    files = "abcdefgh"
    if side == "black":
        rows = [r[::-1] for r in reversed(rows)]
        ranks = ranks[::-1]
        files = files[::-1]
    lines = [f"{n} " + " ".join(r) for n, r in zip(ranks, rows, strict=True)]
    return "\n".join([*lines, "  " + " ".join(files)])
