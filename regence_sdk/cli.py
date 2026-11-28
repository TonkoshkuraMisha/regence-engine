"""regence-coach: coach every game of a PGN file and write it back annotated (ARCHITECTURE §7).

regence-coach <in.pgn> [-o out.pgn] [--depth 10] [--multipv 3] [--side white|black] [--lang ru|en] [--engine PATH]
regence-coach profile <games.pgn> [--player NAME] [--depth 10] [--multipv 3] [--lang ru|en] [--engine PATH]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .coach_interpreter import CoachInterpreter
from .coach_texts import LANGUAGES, Language
from .engine_client import EngineClient, EngineNotFoundError, find_engine_binary
from .pgn import CoachedGame, PgnError, PgnGame, coach_game, parse_pgn, write_pgn
from .profile import player_profile
from .report import game_report, report_tags
from .schemas import Side

EXIT_BAD_PGN = 1
EXIT_NO_ENGINE = 2
EXIT_NO_PLAYER = 3


def annotate(game: PgnGame, summary: list[str], tags: list[tuple[str, str]]) -> PgnGame:
    """The game with the report's tags (replacing same-named ones) and its summary as the first comment."""
    names = {name for name, _ in tags}
    kept = tuple(t for t in game.tags if t[0] not in names)
    comment = " ".join([*summary, *([game.comment] if game.comment else [])])
    return game.model_copy(update={"tags": (*kept, *tags), "comment": comment or None})


async def coach_file(
    engine: Path, games: list[PgnGame], *, depth: int, multipv: int, side: Side | None, language: Language = "ru"
) -> list[PgnGame]:
    out: list[PgnGame] = []
    coach = CoachInterpreter(language=language)
    async with EngineClient(engine) as client:
        for n, game in enumerate(games, 1):
            print(f"game {n}/{len(games)}: {len(game.moves)} moves", file=sys.stderr)
            coached = await coach_game(client, game, depth=depth, multipv=multipv, side=side, coach=coach)
            report = game_report(coached, language)
            out.append(annotate(coached.game, report.summary, report_tags(report)))
    return out


def player_side(game: PgnGame, player: str) -> Side | None:
    """The side whose White/Black tag is `player` (case and blanks ignored), or None."""
    wanted = player.strip().lower()
    for side, tag in (("white", "White"), ("black", "Black")):
        value = game.tag(tag)
        if value is not None and value.strip().lower() == wanted:
            return "white" if side == "white" else "black"
    return None


async def coach_for_profile(
    engine: Path, games: list[PgnGame], *, depth: int, multipv: int, player: str | None
) -> list[CoachedGame]:
    """Every game of the player, coached for the player's side only (every move without a player)."""
    out: list[CoachedGame] = []
    async with EngineClient(engine) as client:
        for n, game in enumerate(games, 1):
            side = player_side(game, player) if player is not None else None
            if player is not None and side is None:
                continue
            print(f"game {n}/{len(games)}: {len(game.moves)} moves", file=sys.stderr)
            out.append(await coach_game(client, game, depth=depth, multipv=multipv, side=side))
    return out


def _engine(path: Path | None) -> Path | None:
    if path is not None and not path.is_file():
        print(f"engine not found: {path}", file=sys.stderr)
        return None
    try:
        return find_engine_binary(path)
    except EngineNotFoundError as e:
        print(str(e), file=sys.stderr)
        return None


def profile_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="regence-coach profile", description="player profile over many games (M18)")
    parser.add_argument("pgn", type=Path, help="input PGN file (UTF-8)")
    parser.add_argument("--player", help="the player's name as in the White/Black tags (default: every move)")
    parser.add_argument("--depth", type=int, default=10)
    parser.add_argument("--multipv", type=int, default=3)
    parser.add_argument("--lang", choices=LANGUAGES, default="ru", help="language of the profile (default: ru)")
    parser.add_argument("--engine", type=Path, help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    args = parser.parse_args(argv)
    try:
        games = parse_pgn(args.pgn.read_text(encoding="utf-8"))
    except PgnError as e:
        print(f"{args.pgn}: {e}", file=sys.stderr)
        return EXIT_BAD_PGN
    if args.player is not None and not any(player_side(g, args.player) for g in games):
        print(f"no game of {args.player} in {args.pgn}", file=sys.stderr)
        return EXIT_NO_PLAYER
    engine = _engine(args.engine)
    if engine is None:
        return EXIT_NO_ENGINE
    language: Language = args.lang
    coached = asyncio.run(coach_for_profile(engine, games, depth=args.depth, multipv=args.multipv, player=args.player))
    profile = player_profile(coached, args.player, language)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
    sys.stdout.write("\n".join(profile.summary) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    if args_in[:1] == ["profile"]:
        return profile_main(args_in[1:])
    parser = argparse.ArgumentParser(prog="regence-coach", description=__doc__.splitlines()[0])
    parser.add_argument("pgn", type=Path, help="input PGN file (UTF-8)")
    parser.add_argument("-o", "--out", type=Path, help="output PGN file (default: stdout)")
    parser.add_argument("--depth", type=int, default=10)
    parser.add_argument("--multipv", type=int, default=3)
    parser.add_argument("--side", choices=["white", "black"], help="coach the moves of one side only")
    parser.add_argument("--lang", choices=LANGUAGES, default="ru", help="language of the comments (default: ru)")
    parser.add_argument("--engine", type=Path, help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    args = parser.parse_args(args_in)

    try:
        games = parse_pgn(args.pgn.read_text(encoding="utf-8"))
    except PgnError as e:
        print(f"{args.pgn}: {e}", file=sys.stderr)
        return EXIT_BAD_PGN
    engine = _engine(args.engine)
    if engine is None:
        return EXIT_NO_ENGINE
    side: Side | None = args.side
    language: Language = args.lang
    coached = asyncio.run(
        coach_file(engine, games, depth=args.depth, multipv=args.multipv, side=side, language=language)
    )
    text = "".join(write_pgn(g) for g in coached)
    if args.out is None:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
        sys.stdout.write(text)
    else:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(coached)} games coached", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
