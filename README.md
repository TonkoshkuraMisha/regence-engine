# regence-engine

An explainable chess engine for **coaching** and **human-like bots**:

- a **C++20 core**: hand-crafted tapered evaluation whose score decomposes *exactly* into 8 positional domains (`EvalTrace`), and a PVS search with transposition table, quiescence + SEE, MultiPV and aspiration windows;
- a **Python 3.12 async SDK** (`regence_sdk`): a coach that explains moves **in Russian**, and stylized bots (Tal, Petrosian, Capablanca, Kasparov, a 1400 club player) that play with their own evaluation and human-like randomness.

The full specification is in [`ARCHITECTURE.md`](ARCHITECTURE.md); the roadmap and verification evidence are in [`TODO.md`](TODO.md). A complete practical guide in Russian (how it works, build, use, test, measure strength, release, deploy) is in [`docs/GUIDE.md`](docs/GUIDE.md).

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

`EngineClient()` finds the engine in this order: an explicit path argument, the `REGENCE_ENGINE_PATH` environment variable, then `build/bin/` of this repository. When the SDK is installed as a wheel elsewhere, pass the path or set `REGENCE_ENGINE_PATH`.

## Quick start: coach

```python
import asyncio

from regence_sdk import CoachInterpreter, EngineClient


async def main() -> None:
    async with EngineClient() as engine:
        coach = CoachInterpreter()
        # Scandinavian Defence after 1.e4 d5 2.exd5 Qxd5 3.Nc3: Black plays 3...Qe4+??
        fen = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"
        verdict = await coach.explain_move(engine, "d5e4", fen, depth=10)
        print(verdict.classification.label_ru)  # грубая ошибка
        print(verdict.summary)
        for insight in verdict.insights:
            print(f"  {insight.term}: {insight.impact_cp:+d} сп — {insight.message}")


asyncio.run(main())
```

```text
грубая ошибка
Qe4+ — грубая ошибка: на 9,6 пешки слабее, чем Qe6+. После Qe4+ и форсированного продолжения вы теряете ферзя; ход Qe6+ этого избегает.
  material: -1002 сп — После Qe4+ и форсированного продолжения вы теряете ферзя; ход Qe6+ этого избегает.
```

The verdict (`MoveExplanation`) contains the classification (best / excellent / good / inaccuracy / mistake / blunder), the expected-score loss, a tactical/positional motif, per-domain `term_deltas`, Russian root causes and both lines in SAN.

### Coach a whole game

```powershell
uv run regence-coach game.pgn -o game_coached.pgn --depth 10
```

Every move gets the coach's Russian verdict as a PGN comment and a NAG for inaccuracies (`?!`), mistakes (`?`) and
blunders (`??`); the game gets `WhiteAccuracy`/`BlackAccuracy` and ACPL tags and a summary such as
«Белые: точность 93 %, без ошибок. Чёрные: точность 68 %, 1 грубая ошибка.» The same is available in Python:
`parse_pgn`, `coach_game`, `game_report`, `write_pgn` (`regence_sdk/pgn.py`, `regence_sdk/report.py`).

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
        print(decision.san, f"p={decision.probability:.2f}", f"think {decision.think_time_s:.1f} s")
        for c in decision.candidates:
            print(f"  {c.san:6} {c.normalized_cp:+5d} cp  p={c.probability:.2f}")


asyncio.run(main())
```

```text
d4 p=0.48 think 1.1 s
  d4      +128 cp  p=0.48
  c3      +128 cp  p=0.48
  O-O      +68 cp  p=0.03
  b4       +49 cp  p=0.01
  d3       +35 cp  p=0.01
  Rf1      +35 cp  p=0.01
```

The bot searches with its personality applied inside the evaluation, then samples among the MultiPV candidates with a temperature that grows as its Elo drops and as the position gets more complex. Candidates that lose more than an Elo-dependent cap are never played. Presets live in `regence_sdk/personalities/*.json` (validated by `BotProfile`); the formulas are in ARCHITECTURE.md §5.

## Playing strength

Estimated **CCRL Blitz-scale rating: about 2750 (95 % interval 2728–2779)**, measured on 2026-11-19 for commit `dfdb5ec` (bench 1,221,316) in a 2,000-game gauntlet against five Stash releases with published CCRL Blitz ratings (ARCHITECTURE.md §9.4):

| Anchor | CCRL Blitz | Games | Regence score |
|---|---|---|---|
| Stash 14 | 2058 | 400 | 97.0 % |
| Stash 17 | 2296 | 400 | 91.6 % |
| Stash 19 | 2472 | 400 | 80.9 % |
| Stash 21 | 2713 | 400 | 61.8 % |
| Stash 25 | 2932 | 400 | 24.6 % |

Time control 10 s + 0.1 s, `Hash=16`, one thread each, balanced `noob_3moves.epd` openings played with both colours. Fit: 2753.6, statistical σ 9.4, anchor σ 8.8. Stash 14 and 17 are outside the informative score range [10 %, 90 %] and are flagged.

Read this number with its caveats. CCRL Blitz is played at 2'+1" on CCRL hardware, this gauntlet at a much shorter time control on one desktop machine. All five anchors come from one engine family, so their rating errors are correlated and the interval is a lower bound on the real uncertainty. Reproduce with:

```powershell
uv run python -m tools.match gauntlet --engine dfdb5ec --expect-bench 1221316 --pairs 200
```

## Protocol summary

The engine speaks UCI on stdin/stdout, plus single-line JSON extensions (`<keyword> {json}`; failures answer `error {"command":...,"message":...}`). Every line is flushed immediately.

| Command | Reply |
|---|---|
| `uci`, `isready`, `ucinewgame`, `setoption`, `position`, `go`, `ponderhit`, `stop`, `quit` | standard UCI (`go` supports depth, movetime, nodes, clock, infinite, ponder, searchmoves, multipv, mate); standard options `Ponder`, `Move Overhead`, `Threads`, `UCI_LimitStrength`/`UCI_Elo`, `UCI_Chess960`, `SyzygyPath`, `SyzygyProbeLimit` |
| `eval_json [weighted]` | `eval_json {EvalTrace}`: 8 domains × colour × (mg, eg), 23 features, `total == Σ cp` |
| `analyse [depth N] [movetime MS] [nodes N] [multipv K] [traces]` | `analysis {...}`: candidates, complexity, root trace |
| `analyze_move move <uci> [depth N] [multipv K] [movetime MS]` | `analyze_move {...}`: best vs played lines, quiet-leaf traces, `delta_trace` |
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
uv build                       # wheel + sdist of the SDK into dist/
```

Contributor and agent rules (toolchain, coding standards, TDD workflow) are in [`CLAUDE.md`](CLAUDE.md).

## Licence

MIT, see [`LICENSE`](LICENSE). The engine binary includes chess-library by disservin (MIT) and Fathom (MIT); their notices and the notes on the statically linked GCC runtime are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). No code from Stockfish or any other GPL engine is used.
