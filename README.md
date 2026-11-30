# regence-engine

An explainable chess engine for **coaching** and **human-like bots**:

- a **C++20 core**: hand-crafted tapered evaluation whose score decomposes *exactly* into 8 positional domains (`EvalTrace`), and a PVS search with transposition table, quiescence + SEE, MultiPV and aspiration windows;
- a **Python 3.12 async SDK** (`regence_sdk`): a coach that explains moves **in English or Ukrainian** (`CoachInterpreter(language="uk")`) and names the tactic behind them (fork, pin, skewer, hanging piece, ignored threat, …), player profiles and training sets built from a player's own games, and stylized bots (Tal, Petrosian, Capablanca, Kasparov, a 1400 club player) that play with their own evaluation and human-like randomness.

The full specification is in [`ARCHITECTURE.md`](ARCHITECTURE.md); the roadmap and verification evidence are in [`TODO.md`](TODO.md). A complete practical guide (how it works, build, use, test, measure strength, release, deploy) is in [`docs/GUIDE.md`](docs/GUIDE.md).

## Requirements

| Component | Version |
|---|---|
| C++ compiler | GCC ≥ 13 (MinGW-w64 UCRT on Windows) or Clang/MSVC with C++20 |
| Build | CMake ≥ 3.24, Ninja |
| Python | 3.12, managed with [uv](https://docs.astral.sh/uv/) |

CMake downloads [chess-library](https://github.com/Disservin/chess-library) (MIT) and [Fathom](https://github.com/jdart1/Fathom) (MIT, Syzygy tablebase probing, plain C) at pinned commits; there are no other C/C++ dependencies.

## Build

```powershell
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++
cmake --build build
```

This optimises for the build machine (`-march=native`). To build a binary for other machines, add `-DREGENCE_PORTABLE=ON` (targets x86-64-v3: any CPU with AVX2, roughly 2015 and newer); the release binaries are built this way. Release Linux binaries are built in the `manylinux_2_28` container with the C++ runtime embedded, so they need only glibc ≥ 2.28 (Ubuntu 20.04+, Debian 10+, RHEL/Rocky/Alma 8+).

The binary is `build/bin/regence_engine.exe` (Windows) or `build/bin/regence_engine` (Linux). MinGW builds are fully static: the only DLL imports are `KERNEL32.dll` and the `api-ms-win-crt-*` runtime.

```powershell
"position startpos`nperft 5" | .\build\bin\regence_engine.exe   # perft {"depth":5,"nodes":4865609,...}
"bench" | .\build\bin\regence_engine.exe                       # deterministic node-count signature
```

## Install the SDK

```powershell
uv sync          # creates .venv with the SDK and the development tools
```

`EngineClient()` finds the engine in this order: an explicit path argument, the `REGENCE_ENGINE_PATH` environment variable, the engine bundled in the platform wheel (`regence_sdk/bin/`), then `build/bin/` of this repository. The release wheels (`win_amd64`, `manylinux_2_28_x86_64`) carry the engine, so `pip install <wheel>` followed by `regence-coach game.pgn` works with no setup; pass the path or set `REGENCE_ENGINE_PATH` to use another engine.

## Quick start: coach

```python
import asyncio

from regence_sdk import CoachInterpreter, EngineClient


async def main() -> None:
    async with EngineClient() as engine:
        coach = CoachInterpreter()
        # Scandinavian Defence after 1.e4 d5 2.exd5 Qxd5 3.Nc3: Black plays 3...Qe4+??
        fen = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"
        verdict = await coach.explain_move(engine, "d5e4", fen)  # depth 12 by default
        print(verdict.classification.value)  # blunder
        print(verdict.summary)
        for insight in verdict.insights:
            print(f"  {insight.term}: {insight.impact_cp:+d} cp: {insight.message}")


asyncio.run(main())
```

```text
blunder
Qe4+ is a blunder: 9.8 pawns worse than Qe6+. Your opponent wins the queen on e4 for nothing: Nxe4.
  material: -1114 cp: Qe4+ leads to a bad trade: you give a queen and 2 bishops for 2 knights, about 9 pawns less in total than after Qe6+.
```

The verdict (`MoveExplanation`) contains the classification (best / excellent / good / inaccuracy / mistake / blunder), the expected-score loss, a tactical/positional motif, per-domain `term_deltas`, root causes in words, the named tactics (`tactics`: the threat the move ignored, the motif it allowed, the one the best move had) and both lines in SAN. For example: *"h6 is a blunder: 4.1 pawns worse than Kd7. The move ignores the threat Nc7+ (a fork)."* With
`CoachInterpreter(language="uk")` the same verdict is in Ukrainian: *"h6 — груба помилка: на 4,1 пішака слабше, ніж Kd7.
Хід не відповідає на загрозу Nc7+ (вилка)."* The engine detects 15 tactical motifs (ARCHITECTURE §6.7); their accuracy against the Lichess puzzle themes is measured by `uv run python -m tools.motifbench run` (§11.4).

### Coach a whole game

```powershell
uv run regence-coach game.pgn -o game_coached.pgn          # depth 12 by default; --depth 10 is about 3x faster
uv run regence-coach game.pgn --elo 1000                   # for a beginner: one cause, in plain words
uv run regence-coach game.pgn -o game_coached.pgn --lang uk   # Ukrainian comments
```

Every move gets the coach's verdict (English by default, Ukrainian with `--lang uk`) as a PGN comment and a NAG for inaccuracies (`?!`), mistakes (`?`) and
blunders (`??`); the game gets `WhiteAccuracy`/`BlackAccuracy` and ACPL tags and a summary such as
"White: accuracy 93%, no mistakes. Black: accuracy 68%, 1 blunder." The same is available in Python:
`parse_pgn`, `coach_game`, `game_report`, `write_pgn` (`regence_sdk/pgn.py`, `regence_sdk/report.py`).

### Your own games: profile and training

```powershell
uv run regence-coach fetch MyNick --max 30 -o my_games.pgn              # latest games from the public Lichess API (no token)
uv run regence-coach profile my_games.pgn --player MyNick              # errors by phase, time, tactics; main weaknesses
uv run regence-coach train my_games.pgn --player MyNick -o training.pgn  # "find the best move" from your mistakes
uv run regence-coach spar --elo 1200 --opening "e4 e5"                   # a game against a bot of your level, then a review
uv run regence-coach review training.pgn --list                          # due today (spaced repetition kept in the file)
```

## Quick start: stylized bot

```python
import asyncio

from regence_sdk import BotSelector, EngineClient, available_profiles, load_profile


async def main() -> None:
    # ['capablanca_clarity', 'club_1400', 'kasparov_dynamic', 'petrosian_iron', 'tal_attacker']
    print(available_profiles())
    async with EngineClient() as engine:
        bot = BotSelector(load_profile("tal_attacker"), seed=7)  # same seed => same game
        decision = await bot.choose_move(
            engine, moves=["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "f8c5"], remaining_s=300, increment_s=2
        )
        print(decision.san, decision.source, f"p={decision.probability:.2f}", f"think {decision.think_time_s:.1f} s")
        for c in decision.candidates:
            print(f"  {c.san:6} {c.normalized_cp:+5d} cp  p={c.probability:.2f}")


asyncio.run(main())
```

```text
c3 book p=0.44 think 1.3 s
  c3        +0 cp  p=0.44
  O-O       +0 cp  p=0.20
  d3        +0 cp  p=0.15
  b4        +0 cp  p=0.13
  Nc3       +0 cp  p=0.03
  d4        +0 cp  p=0.03
```

Here the move comes from the human opening book shipped with the SDK (`source` is `book`): the candidates are the
moves players of the bot's rating band chose in this position, with their frequencies, and no search runs. Out of
the book (`source` is `search`), the bot searches with its personality applied inside the evaluation, then samples among the MultiPV candidates with a temperature that grows as its Elo drops and as the position gets more complex. Candidates that lose more than an Elo-dependent cap are never played. Presets live in `regence_sdk/personalities/*.json` (validated by `BotProfile`); the formulas are in ARCHITECTURE.md §5.

**Bot levels are not calibrated yet.** `TargetElo`, `UCI_Elo` and the preset names (`club_1400` included) set the
temperature formula of ARCHITECTURE.md §5.3; nobody has measured yet that a bot with `TargetElo` 1400 plays at 1400.
The engine behind the bots became much stronger in 0.2.0, so every level plays stronger than the same level did in
0.1.1. Calibration against rated opponents is milestone M11 (TODO.md); until it is done, treat the levels as relative
("lower is weaker"), not as ratings. The engine and the SDK now draw moves with one portable sampler, so the same seed
gives the same move on every platform, but other moves than the same seed gave in 0.1.1.

## Playing strength

Latest measurement: **about 2971 on the CCRL Blitz scale (95 % interval 2937–3006)**, on 2026-11-27 for the
release candidate `811f75a` (bench 500,127, the search 0.2.0 ships), in an 800-game gauntlet against two Stash releases with published CCRL
Blitz ratings (ARCHITECTURE.md §9.4):

| Anchor | CCRL Blitz | Games | Regence score |
|---|---|---|---|
| Stash 21 | 2713 | 400 | 81.0 % |
| Stash 25 | 2932 | 400 | 56.1 % |

Time control 10 s + 0.1 s, `Hash=16`, one thread each, balanced `noob_3moves.epd` openings played with both colours.
Fit: σ_stat 12.2, σ_anchor 12.7; both anchors are inside the informative score range [10 %, 90 %]. Stash 19 (2472),
used before, was left out: the previous measurement already scored 93 % against it. Earlier measurements in the same
kind of gauntlet: about 2937 (2907–2967) for `6da70ab` on 2026-11-20, before time management and singular
extensions; version 0.1.1 about 2750 (2728–2779). At the long time control 40 s + 0.4 s, 0.2.0 scored +217 Elo
(95 %: +192 … +245) against 0.1.1 in 400 self-play games.

Read these numbers with their caveats. CCRL Blitz is played at 2'+1" on CCRL hardware, this gauntlet at a much
shorter time control on one desktop machine. All anchors come from one engine family, so their rating errors are
correlated and the interval is a lower bound on the real uncertainty. Reproduce with:

```powershell
uv run python -m tools.match gauntlet --engine 811f75a --expect-bench 500127 --pairs 200 --anchors stash-21,stash-25
```

## Protocol summary

The engine speaks UCI on stdin/stdout, plus single-line JSON extensions (`<keyword> {json}`; failures answer `error {"command":...,"message":...}`). Every line is flushed immediately.

| Command | Reply |
|---|---|
| `uci`, `isready`, `ucinewgame`, `setoption`, `position`, `go`, `ponderhit`, `stop`, `quit` | standard UCI (`go` supports depth, movetime, nodes, clock, infinite, ponder, searchmoves, multipv, mate); standard options `Ponder`, `Move Overhead`, `Threads`, `UCI_LimitStrength`/`UCI_Elo`, `UCI_Chess960`, `SyzygyPath`, `SyzygyProbeLimit` |
| `eval_json [weighted]` | `eval_json {EvalTrace}`: 8 domains × colour × (mg, eg), 23 features, `total == Σ cp` |
| `analyse [depth N] [movetime MS] [nodes N] [multipv K] [traces]` | `analysis {...}`: candidates, complexity, root trace |
| `analyze_move move <uci> [depth N] [multipv K] [movetime MS]` | `analyze_move {...}`: best vs played lines, quiet-leaf traces, `delta_trace`, tactical `motifs` of both lines, the `threat` before the move |
| `motifs [quiet] [moves ...]` | `motifs {...}`: tactical motifs of any line from the current position |
| `protocol`, `id <n> <command>` | protocol version (1.2); request ids echoed in every JSON reply |
| `set_personality json {...}` | `personality {...}`: partial, validated, atomic hot-swap |
| `perft N`, `divide N` | node counts |
| `see <uci>`, `allocs`, `bench [depth N]`, `d` | diagnostics |
| `replay [quiet] (startpos\|fen F) moves ...` | `replay {...}`: a game in SAN or UCI as UCI/SAN/FEN per ply and its outcome (PGN import) |
| `eval_params [set i mg eg \| reset]`, `eval_coeffs` | tunable evaluation parameters and their coefficients in the current position (Texel tuning) |

Details and schemas: ARCHITECTURE.md §6.

## Development

```powershell
uv run ruff check .            # lint
uv run ruff format --check .   # formatting
uv run mypy regence_sdk tests tools  # strict type checking
uv run pytest -v               # 400+ tests, about 1 minute (needs the built engine)
uv run pytest -m "not slow"    # skip the stress, soak and statistical tests
uv run pytest -m "not timing"  # skip wall-clock checks (for sanitizer or Debug engines)
uv build                       # pure-Python wheel + sdist into dist/ (tools.wheel adds the engine, see docs/GUIDE.md §9)
```

Contributor and agent rules (toolchain, coding standards, TDD workflow) are in [`CLAUDE.md`](CLAUDE.md).

## Licence

MIT, see [`LICENSE`](LICENSE). The engine binary includes chess-library by disservin (MIT) and Fathom (MIT); their notices and the notes on the statically linked GCC runtime are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). No code from Stockfish or any other GPL engine is used.
