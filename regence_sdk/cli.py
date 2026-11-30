"""regence-coach: coach every game of a PGN file and write it back annotated (ARCHITECTURE §7).

regence-coach <in.pgn> [-o out.pgn] [--depth 12] [--multipv 3] [--side white|black] [--lang en|uk] [--elo N]
              [--engine PATH]
regence-coach profile <games.pgn> [--player NAME] [--depth 12] [--multipv 3] [--lang en|uk] [--elo N] [--engine PATH]
regence-coach train <games.pgn> --player NAME [-o training.pgn] [--depth 12] [--multipv 3] [--lang en|uk] [--elo N]
                    [--engine PATH]
regence-coach review <training.pgn> (--list | <n> right|wrong)
regence-coach spar --elo N [--color white|black] [--fen FEN] [--opening MOVES] [--exercise training.pgn --number K]
                   [--seed S] [--depth 12] [--lang en|uk] [--engine PATH] [-o game.pgn]
regence-coach fetch <lichess username> [--max 20] [--perf blitz,rapid] [--casual] [-o games.pgn]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from .coach_interpreter import COACH_DEPTH, CoachInterpreter
from .coach_texts import LANGUAGES, Language, coach_texts
from .engine_client import EngineClient, EngineCommandError, EngineNotFoundError, find_engine_binary
from .engine_pool import EnginePool
from .lichess import LichessError, fetch_games
from .pgn import CoachedGame, PgnError, PgnGame, coach_game, parse_pgn, write_pgn
from .profile import player_profile, player_side
from .report import game_report, report_tags
from .schemas import Side
from .sparring import Sparring, board_text
from .training import due, exercises, merge, review

EXIT_BAD_PGN = 1
EXIT_NO_ENGINE = 2
DEPTH_HELP = f"search depth per move (default: {COACH_DEPTH})"
JOBS_HELP = "engine processes for the games (default: one per processor, at most 4); the output does not change"
ELO_HELP = "the player's rating: plainer words and one cause below 1200, two causes below 1800 (default: three)"
EXIT_NO_PLAYER = 3
EXIT_LICHESS = 4
EXIT_BAD_START = 5  # spar: an illegal opening or FEN, or no such exercise


def annotate(game: PgnGame, summary: list[str], tags: list[tuple[str, str]]) -> PgnGame:
    """The game with the report's tags (replacing same-named ones) and its summary as the first comment."""
    names = {name for name, _ in tags}
    kept = tuple(t for t in game.tags if t[0] not in names)
    comment = " ".join([*summary, *([game.comment] if game.comment else [])])
    return game.model_copy(update={"tags": (*kept, *tags), "comment": comment or None})


def default_jobs() -> int:
    """Engine processes for coaching many games: one per processor, at most 4."""
    return max(1, min(4, os.cpu_count() or 1))


async def coach_games(
    engine: Path,
    games: list[tuple[PgnGame, Side | None]],
    *,
    depth: int,
    multipv: int,
    coach: CoachInterpreter,
    jobs: int,
) -> list[CoachedGame]:
    """Coaches (game, side) pairs on `jobs` engines; each game after ucinewgame, results in input order."""
    done = 0

    async with EnginePool(jobs, path=engine, max_waiting=len(games)) as pool:

        async def one(game: PgnGame, side: Side | None) -> CoachedGame:
            nonlocal done

            async def job(client: EngineClient) -> CoachedGame:
                await client.new_game()  # an empty table: the result does not depend on --jobs or the order
                return await coach_game(client, game, depth=depth, multipv=multipv, side=side, coach=coach)

            coached = await pool.run(job)
            done += 1
            print(f"game {done}/{len(games)}: {len(game.moves)} moves", file=sys.stderr)
            return coached

        return list(await asyncio.gather(*(one(g, s) for g, s in games)))


async def coach_file(
    engine: Path,
    games: list[PgnGame],
    *,
    depth: int,
    multipv: int,
    side: Side | None,
    language: Language = "en",
    player_elo: int | None = None,
    jobs: int = 1,
) -> list[PgnGame]:
    coach = CoachInterpreter(language=language, player_elo=player_elo)
    coached = await coach_games(
        engine, [(g, side) for g in games], depth=depth, multipv=multipv, coach=coach, jobs=jobs
    )
    out: list[PgnGame] = []
    for c in coached:
        report = game_report(c, language)
        out.append(annotate(c.game, report.summary, report_tags(report)))
    return out


async def coach_for_profile(
    engine: Path,
    games: list[PgnGame],
    *,
    depth: int,
    multipv: int,
    player: str | None,
    language: Language = "en",
    player_elo: int | None = None,
    jobs: int = 1,
) -> list[CoachedGame]:
    """Every game of the player, coached for the player's side only (every move without a player)."""
    chosen: list[tuple[PgnGame, Side | None]] = []
    for game in games:
        side = player_side(game, player) if player is not None else None
        if player is None or side is not None:
            chosen.append((game, side))
    coach = CoachInterpreter(language=language, player_elo=player_elo)
    return await coach_games(engine, chosen, depth=depth, multipv=multipv, coach=coach, jobs=jobs)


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
    parser.add_argument("--depth", type=int, default=COACH_DEPTH, help=DEPTH_HELP)
    parser.add_argument("--elo", type=int, help=ELO_HELP)
    parser.add_argument("--jobs", type=int, default=default_jobs(), help=JOBS_HELP)
    parser.add_argument("--multipv", type=int, default=3)
    parser.add_argument("--lang", choices=LANGUAGES, default="en", help="language of the profile (default: en)")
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
    coached = asyncio.run(
        coach_for_profile(
            engine,
            games,
            depth=args.depth,
            multipv=args.multipv,
            player=args.player,
            language=language,
            player_elo=args.elo,
            jobs=args.jobs,
        )
    )
    profile = player_profile(coached, args.player, language)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
    sys.stdout.write("\n".join(profile.summary) + "\n")
    return 0


def _read_games(path: Path) -> list[PgnGame] | None:
    try:
        return parse_pgn(path.read_text(encoding="utf-8"))
    except PgnError as e:
        print(f"{path}: {e}", file=sys.stderr)
        return None


def train_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="regence-coach train", description="exercises from the player's mistakes")
    parser.add_argument("pgn", type=Path, help="input PGN file (UTF-8)")
    parser.add_argument("--player", required=True, help="the player's name as in the White/Black tags")
    parser.add_argument("-o", "--out", type=Path, help="training PGN: merged into when it exists (default: stdout)")
    parser.add_argument("--depth", type=int, default=COACH_DEPTH, help=DEPTH_HELP)
    parser.add_argument("--elo", type=int, help=ELO_HELP)
    parser.add_argument("--jobs", type=int, default=default_jobs(), help=JOBS_HELP)
    parser.add_argument("--multipv", type=int, default=3)
    parser.add_argument("--lang", choices=LANGUAGES, default="en", help="language of the comments (default: en)")
    parser.add_argument("--engine", type=Path, help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    args = parser.parse_args(argv)
    games = _read_games(args.pgn)
    old: list[PgnGame] = []
    if games is None:
        return EXIT_BAD_PGN
    if args.out is not None and args.out.exists():
        existing = _read_games(args.out)
        if existing is None:
            return EXIT_BAD_PGN
        old = existing
    if not any(player_side(g, args.player) for g in games):
        print(f"no game of {args.player} in {args.pgn}", file=sys.stderr)
        return EXIT_NO_PLAYER
    engine = _engine(args.engine)
    if engine is None:
        return EXIT_NO_ENGINE
    language: Language = args.lang
    coached = asyncio.run(
        coach_for_profile(
            engine,
            games,
            depth=args.depth,
            multipv=args.multipv,
            player=args.player,
            language=language,
            player_elo=args.elo,
            jobs=args.jobs,
        )
    )
    fresh = exercises(coached, args.player)
    training = merge(old, fresh)
    text = "".join(write_pgn(g) for g in training)
    if args.out is None:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
        sys.stdout.write(text)
    else:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(training) - len(old)} new exercises, {len(training)} in total", file=sys.stderr)
    return 0


def review_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="regence-coach review", description="answer the due training exercises")
    parser.add_argument("training", type=Path, help="training PGN written by `regence-coach train`")
    parser.add_argument("--list", action="store_true", help="print the due exercises")
    parser.add_argument("n", nargs="?", type=int, help="number of the due exercise (1-based, as --list prints)")
    parser.add_argument("answer", nargs="?", choices=["right", "wrong"])
    args = parser.parse_args(argv)
    training = _read_games(args.training)
    if training is None:
        return EXIT_BAD_PGN
    pending = due(training)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
    if args.list or args.n is None:
        for i, g in enumerate(pending, 1):
            sys.stdout.write(f"{i}. {g.tag('FEN')} (played {g.tag('Mistake')})\n")
        print(f"{len(pending)} due of {len(training)}", file=sys.stderr)
        return 0
    if args.answer is None or not 1 <= args.n <= len(pending):
        print(f"give the number of a due exercise (1..{len(pending)}) and right or wrong", file=sys.stderr)
        return EXIT_BAD_PGN
    target = pending[args.n - 1]
    i = next(k for k, g in enumerate(training) if g is target)
    training[i] = review(target, args.answer == "right")
    text = "".join(write_pgn(g) for g in merge(training, []))
    args.training.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write(f"next {training[i].tag('Due')} (in {training[i].tag('Interval')} d)\n")
    return 0


def fetch_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="regence-coach fetch", description="a player's latest games from Lichess")
    parser.add_argument("username", help="Lichess username")
    parser.add_argument("--max", type=int, default=20, help="number of games (default: 20)")
    parser.add_argument("--perf", help="game speeds, e.g. blitz,rapid (default: all)")
    parser.add_argument("--casual", action="store_true", help="include casual games (default: rated only)")
    parser.add_argument("-o", "--out", type=Path, help="output PGN file (default: stdout)")
    args = parser.parse_args(argv)
    try:
        text = fetch_games(args.username, args.max, rated_only=not args.casual, perf=args.perf)
    except LichessError as e:
        print(str(e), file=sys.stderr)
        return EXIT_LICHESS
    if args.out is None:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
        sys.stdout.write(text)
    else:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    count = text.count("[Event ")
    print(f"{count} games of {args.username}", file=sys.stderr)
    return 0


async def spar_game(engine: Path, args: argparse.Namespace, exercise: PgnGame | None) -> PgnGame | None:
    """The interactive game (moves from stdin, board and replies on stderr) and its review; None for a bad start."""
    texts = coach_texts(args.lang)
    async with EngineClient(engine) as client:
        if exercise is not None:
            s = Sparring.from_exercise(client, exercise, player_elo=args.elo, seed=args.seed, language=args.lang)
        else:
            opening = args.opening.split() if args.opening else []
            s = Sparring(
                client, player_elo=args.elo, color=args.color, fen=args.fen, opening=opening, seed=args.seed,
                language=args.lang,
            )  # fmt: skip
        try:
            await s.start()
        except EngineCommandError as e:
            print(e.message, file=sys.stderr)
            return None
        print(texts.spar_hint(), file=sys.stderr)
        if s.ply_count > s.opening_plies:
            print(texts.spar_bot(s.sans[-1]), file=sys.stderr)
        while s.result == "*":
            print(board_text(s.fen, s.color), file=sys.stderr)
            print("> ", end="", file=sys.stderr, flush=True)
            line = sys.stdin.readline()
            if not line:
                break  # end of input: the game stays unfinished
            move = line.strip()
            if not move:
                continue
            if move.lower() == "resign":
                s.resign()
                break
            try:
                turn = await s.play(move)
            except EngineCommandError:
                print(texts.spar_illegal(move), file=sys.stderr)
                continue
            if turn.bot_san is not None:
                print(texts.spar_bot(turn.bot_san), file=sys.stderr)
        print(texts.spar_result(s.result), file=sys.stderr)
        review = await s.review(depth=args.depth)
        for explanation in review.explanations:
            print(explanation.summary, file=sys.stderr)
        return s.annotated(review)


def spar_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="regence-coach spar", description="a game against a bot of your level (M18)")
    parser.add_argument(
        "--elo", type=int, required=True, help="your rating: the bot plays at it, the review speaks to it"
    )
    parser.add_argument("--color", choices=["white", "black"], default="white")
    parser.add_argument("--fen", help="start position (default: the initial position)")
    parser.add_argument("--opening", help='moves played before the game, e.g. "e4 e5 Nf3"')
    parser.add_argument("--exercise", type=Path, help="training PGN (regence-coach train): start from an exercise")
    parser.add_argument("--number", type=int, default=1, help="which exercise of --exercise (default: 1)")
    parser.add_argument("--seed", type=int, help="the bot's random seed (default: a new one each game)")
    parser.add_argument("--depth", type=int, default=COACH_DEPTH, help=DEPTH_HELP)
    parser.add_argument("--lang", choices=LANGUAGES, default="en", help="language (default: en)")
    parser.add_argument("--engine", type=Path, help="regence_engine binary (default: $REGENCE_ENGINE_PATH, build/bin)")
    parser.add_argument("-o", "--out", type=Path, help="the reviewed game as PGN (default: stdout)")
    args = parser.parse_args(argv)
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # the board and replies are UTF-8
    exercise = None
    if args.exercise is not None:
        games = _read_games(args.exercise)
        if games is None:
            return EXIT_BAD_PGN
        if not 1 <= args.number <= len(games) or games[args.number - 1].start_fen is None:
            print(f"no exercise {args.number} with a FEN in {args.exercise}", file=sys.stderr)
            return EXIT_BAD_START
        exercise = games[args.number - 1]
    engine = _engine(args.engine)
    if engine is None:
        return EXIT_NO_ENGINE
    game = asyncio.run(spar_game(engine, args, exercise))
    if game is None:
        return EXIT_BAD_START
    text = write_pgn(game)
    if args.out is None:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # sys.stdout is a TextIOWrapper here
        sys.stdout.write(text)
    else:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    if args_in[:1] == ["fetch"]:
        return fetch_main(args_in[1:])
    if args_in[:1] == ["profile"]:
        return profile_main(args_in[1:])
    if args_in[:1] == ["train"]:
        return train_main(args_in[1:])
    if args_in[:1] == ["review"]:
        return review_main(args_in[1:])
    if args_in[:1] == ["spar"]:
        return spar_main(args_in[1:])
    parser = argparse.ArgumentParser(prog="regence-coach", description=__doc__.splitlines()[0])
    parser.add_argument("pgn", type=Path, help="input PGN file (UTF-8)")
    parser.add_argument("-o", "--out", type=Path, help="output PGN file (default: stdout)")
    parser.add_argument("--depth", type=int, default=COACH_DEPTH, help=DEPTH_HELP)
    parser.add_argument("--elo", type=int, help=ELO_HELP)
    parser.add_argument("--jobs", type=int, default=default_jobs(), help=JOBS_HELP)
    parser.add_argument("--multipv", type=int, default=3)
    parser.add_argument("--side", choices=["white", "black"], help="coach the moves of one side only")
    parser.add_argument("--lang", choices=LANGUAGES, default="en", help="language of the comments (default: en)")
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
        coach_file(
            engine,
            games,
            depth=args.depth,
            multipv=args.multipv,
            side=side,
            language=language,
            player_elo=args.elo,
            jobs=args.jobs,
        )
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
