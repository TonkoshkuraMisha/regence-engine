# Regence: project guide

A practical guide: what the product is, how it works, and how to build, run, test, measure, release and deploy it. The exact specification (formulas, protocol, JSON schemas) is in [`ARCHITECTURE.md`](../ARCHITECTURE.md); the roadmap and the evidence for every milestone are in [`TODO.md`](../TODO.md); the rules for developers and agents are in [`CLAUDE.md`](../CLAUDE.md).

**How this document stays current.** It describes the `master` branch. The test `tests/test_docs.py` checks it against the code: every UCI option the engine declares, every `tools.match` subcommand, every pytest marker, every `REGENCE_*` CMake option and every CI job must be mentioned here, otherwise CI is red. The rule in `CLAUDE.md` §5 requires updating this file in the same commit that changes user-visible behaviour.

---

## 1. What the product is

Regence is a chess engine for **teaching** and **human-like bots**. It has two parts:

| Part | Language | What it does |
|---|---|---|
| Engine `regence_engine` | C++20 | Plays and analyses. Speaks the standard **UCI** protocol (any chess GUI understands it) and extensions with single-line JSON replies. |
| SDK `regence_sdk` | Python 3.12, asyncio | Runs the engine as a subprocess and offers an API: a **coach** that explains moves in English (or Ukrainian) and **stylized bots** (Tal, Petrosian, Capablanca, Kasparov, a 1400 club player). |

The main difference from ordinary engines: the evaluation of a position **splits exactly** into 8 understandable domains (material, piece placement, pawn structure, mobility, king safety, threats, space and outposts, tempo). So the coach can say not only "the move is bad" but also why: "you lose the queen", "you create an isolated pawn", "you weaken the king's cover".

```mermaid
flowchart LR
    App["Your application<br/>(Python)"] -->|asyncio API| SDK["regence_sdk<br/>EngineClient · CoachInterpreter · BotSelector"]
    SDK -->|stdin/stdout, UCI + JSON| Engine["regence_engine<br/>(C++20)"]
    GUI["Chess GUI<br/>(Arena, Cute Chess, ...)"] -->|UCI| Engine
    Engine --> Eval["EvalTrace evaluation<br/>8 domains"]
    Engine --> Search["PVS search<br/>TT, qsearch, MultiPV"]
```

## 2. How it works

### 2.1 Evaluation (`EvalTrace`)

For every position the engine computes the 8 domains separately for White and Black, in the middlegame and the endgame, and blends them by game phase. The total is **exactly equal** to the sum of the domains, and the evaluation is mirror-symmetric (a position and its mirror image with colours swapped get the same score). This is pinned by 160 tests on 50 positions. To see the breakdown: the `eval_json` command or `EngineClient.eval_json()`.

### 2.2 Search

Iterative deepening with PVS, a transposition table (TT), quiescence search with SEE, MultiPV (several best lines at once), aspiration windows, pruning and reductions (null move, RFP, LMP, LMR, futility, SEE pruning, IIR), move histories, correction history, singular extensions, time management by the stability of the best move. The full list with parameters is in `ARCHITECTURE.md` §4.

**Syzygy endgame tablebases** (through the Fathom library, MIT) are enabled with the `SyzygyPath` option. The search then knows the exact result of positions with few pieces (win, draw, loss), and at the root `go` keeps only the moves that preserve the best result under the 50-move rule (by DTZ). A tablebase win is shown as `score cp 8999` (above any evaluation, below any mate). The engine does not contain the tables; they are downloaded separately (§4.1).

The search is **deterministic**: with one thread the same position and depth give the same tree. Its "fingerprint" is the `bench` command: the node count on 8 fixed positions. Any change to search or evaluation changes this number, and it is recorded in the commit message as a `Bench: <n>` line.

### 2.3 Coach

`analyze_move` searches the best move and the played move, follows both lines to a quiet position and compares the evaluations of these final positions by domain (`delta_trace`). The SDK (`CoachInterpreter`) classifies the move by the loss of winning probability (best / excellent / good / inaccuracy / mistake / blunder), picks up to three main causes and words them in Russian. With `CoachInterpreter(player_elo=…)` (`--elo N` on the command line) the presentation depends on the player's level, while the verdict on the move does not: below 1200 one cause in plain words ("Your piece was left unprotected", no "outposts" or "mobility"), 1200–1799 two causes, from 1800 and without a rating three. With a rating the coach also looks into the human opening book (§6.4): in an opening position the last sentence says how often people of your level play this and what players from 2200 choose most often, for example "45 % of players at your level play this. Players from 2200 (Lichess) most often choose d4 (45 %)." (the book's ratings are Lichess ratings; at least 30 games of the band in this position are needed). The best and excellent moves (a loss below 2 points of probability) get no causes: such a move is not nit-picked.

Since M16 the coach also names the tactic: if a move allows a fork, a hanging piece, a skewer, a discovered attack or check, a double check, an overloaded defender, a deflection, a decoy, a pin, a trapped piece, an intermezzo, an x-ray, a back-rank mate or a smothered mate (or misses such a blow that the best move has), it is the second sentence of the summary, for example "h6 is a blunder: 4.6 pawns worse than Kd7. The opponent replies with a knight fork: Nc7+ hits both the rook on a8 and the king on e8." Causes by evaluation domain stay in `insights`, blows in `tactics` (at most one allowed and one missed). Only motifs whose precision against the Lichess themes is at least 50 % are named (ARCHITECTURE §7, §11.4), both on puzzle solutions and among what the coach would name from the engine's own analysis. Today that is every motif except mate itself (a separate phrase covers it) and removal of the defender (40 % by the engine's analysis: the tail of the line is exchanges, and the captured defender is rarely the point there). Overloading has no theme of its own in Lichess; its precision is measured on the themes "deflection" and "attraction".

The coach also looks at the **threat**: what the opponent would play if the side to move passed (a search after a null move 2 plies shallower, the `threat` field of `analyze_move`). If the move is an inaccuracy or worse, passing costs at least 1 pawn and the opponent carries out that threat at once, the first sentence is "The move does not answer the threat Nc7+ (fork)." The threat search adds about 5 % of nodes to a move analysis.

If Syzygy tables are enabled and the position has few pieces, `analyze_move` adds the exact tablebase result (the `tablebase` field: win, draw, loss, and also a win or a loss that the 50-move rule turns into a draw). The coach relies on it instead of the evaluation: a move that gives away a win or a draw is a blunder with an explanation like "By the Syzygy tables the position was won, and after Qd4+ it is a draw. Qf3 kept the win."

### 2.4 Bots

A bot searches **with its personality weights** inside the evaluation (Tal values attack and threats, Petrosian safety), gets several candidates (MultiPV) and picks among them at random by a Boltzmann distribution. The temperature rises as the target rating gets lower and the position more complex; moves that lose too much are excluded. Time per move imitates a human. With the same `seed` a game repeats exactly. The engine and the SDK choose the move with the same generator (SplitMix64 and the inverse distribution function, ARCHITECTURE §5.5), so with the same seed and the same candidates the move is the same on any platform and with any compiler.

In the opening a bot can play from the **human book**: which moves living players of its level chose in this
position on Lichess and how often (§6.4). A book move is chosen at random in proportion to its frequency, without search.
When the position leaves the book, the bot starts thinking on its own.

> **Important.** The `TargetElo` levels and the `club_1400` preset are **not yet calibrated by games** (this is milestone M11). The real strength of a bot at a given level has not been measured.

## 3. Building

### 3.1 Requirements

| Component | Version |
|---|---|
| Compiler | GCC ≥ 13 (on Windows MinGW-w64 UCRT; the project uses GCC 16.2.0) or Clang/MSVC with C++20 |
| Build | CMake ≥ 3.24, Ninja |
| Python | 3.12 through [uv](https://docs.astral.sh/uv/) |

On Windows the compiler, CMake and Ninja are installed with WinGet. If after installation they are not found in a new PowerShell session, add them to `PATH` with the command from `CLAUDE.md` §1.

### 3.2 Building the engine

```powershell
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++
cmake --build build
```

Binary: `build/bin/regence_engine.exe` (Windows) or `build/bin/regence_engine` (Linux). Next to it `regence_selftest` is built (a self-check of the core as a library, run by `tests/test_cpp_selftest.py`) and `regence_unit` (unit tests of the core with doctest, run by `tests/test_cpp_unit.py`; it can also be run directly: `.\build\bin\regence_unit.exe`). The chess-library (moves) and Fathom (Syzygy tables) libraries are downloaded by CMake automatically at pinned commits.

CMake options:

| Option | Default | Purpose |
|---|---|---|
| `REGENCE_PORTABLE` | `OFF` | `ON` builds for x86-64-v3 (any processor with AVX2, roughly from 2015) instead of `-march=native`. **This is the only way to build binaries for other machines and releases.** A local build without it may contain AVX-512 and not start on another processor. |
| `REGENCE_SANITIZE` | empty | For example `address,undefined`: a build with ASan/UBSan to find memory errors. Only for CI and debugging. |
| `REGENCE_UNIT_TESTS` | `ON` | Builds `regence_unit`: the C++ unit tests of the core (doctest, `tests/cpp/unit_*.cpp`; run by `tests/test_cpp_unit.py`). doctest is fetched through git at a pinned commit. `OFF` builds without the tests and without downloading doctest. |
| `REGENCE_COVERAGE` | `OFF` | Instruments the core for line coverage (`--coverage`, atomic counters); gcovr builds the report (§5.2.2). A separate build folder, not for releases. |
| `REGENCE_FUZZ` | `OFF` | Builds the fuzzing targets from `fuzz/` (a separate build folder, see §5.5). |
| `REGENCE_LIBFUZZER` | `OFF` | Links the fuzzing targets with libFuzzer (Clang only, as CI does); without it our own driver `fuzz/standalone_main.cpp` is used, which also works with MinGW. |

### 3.3 Checking that everything works

```powershell
"position startpos`nperft 5" | .\build\bin\regence_engine.exe   # perft {"depth":5,"nodes":4865609,...}
"bench" | .\build\bin\regence_engine.exe                       # bench {"depth":10,...,"nodes":<signature>}
```

`perft 5` must always give 4,865,609. The `bench` value must match the last `Bench:` line in `git log`.

### 3.4 Python environment

```powershell
uv sync      # creates .venv with the SDK and the development tools
```

Only `uv`: no `pip install`; dependencies are added with `uv add` / `uv add --dev`.

## 4. How to use it

### 4.1 As a UCI engine in a chess program

Add `regence_engine.exe` as a UCI engine to a chess program with UCI support (for example Arena, Cute Chess or Banksia): give the path to the file, and the program reads the options itself. Pondering, time control and Chess960 are supported. Compatibility is checked automatically: all 40 steps of `fastchess --compliance` and 500 games through `tools.gui_games`. The engine has not been checked by hand in specific GUIs.

Options the engine declares:

| Option | Type | What it does |
|---|---|---|
| `Hash` | 1–4096 MB, default 16 | Size of the transposition table. |
| `Clear Hash` | button | Clears the TT. |
| `MultiPV` | 1–64 | How many best lines to show. |
| `Threads` | 1 (1–64) | Number of search threads for `go` (Lazy SMP: the helpers share only the transposition table with the main search). 4 threads against 1 give about +180 Elo. `bench`, `analyse`, `analyze_move`, `explain` and `eval_json` always compute in one thread, so their result does not depend on `Threads`. |
| `Ponder` | flag | Declares support for pondering (thinking on the opponent's time). |
| `Move Overhead` | 0–5000 ms, default 10 | A margin for GUI and network delays, subtracted from every time budget. |
| `UCI_LimitStrength`, `UCI_Elo` | flag, 400–3200 | The standard strength limit; the same as `BotMode` and `TargetElo`. |
| `UCI_Chess960` | flag | Chess960 (castling as "king takes rook"). |
| `SyzygyPath` | string, default `<empty>` | Folders with Syzygy tables (`.rtbw`, `.rtbz`); several folders separated by `;` on Windows and `:` on Linux. The engine replies `info string Syzygy tablebases: largest N pieces`. `<empty>` unloads the tables. |
| `SyzygyProbeLimit` | 0–7, default 7 | Maximum number of pieces (kings and pawns included) for a tablebase probe; 0 disables probing. |
| `PersonalityName` | string | Name of the personality (for reference). |
| `SearchFeatures` | string, `all` | Switching off individual search techniques for tests and "with and without the technique" SPRTs: `all,-nmp,-se` and so on. Switches: `rfp`, `nmp`, `iir`, `se`, `lmp`, `futility`, `see_pruning`, `lmr`, `correction`, `aspiration`. A change clears the hash and the histories; `bench` always runs with every technique. Leave it alone for play. |
| `W_Material`, `W_PSQT`, `W_PawnStructure`, `W_Mobility`, `W_KingSafety`, `W_Threats`, `W_Space`, `W_Tempo` | 0–400 %, default 100 | Weights of the evaluation domains: the playing style. |
| `Aggression`, `Caution` | 0–400 % | Weight of pressure on the enemy king and of care for one's own. |
| `Contempt` | −500…500 cp | Dislike of draws. |
| `BotMode` | flag | Bot mode: the move is chosen at random among the candidates. |
| `TargetElo` | 400–3200 | Target level of the bot (not calibrated, see §2.4). |
| `Temperature` | 0–1000, default 10 | Base choice temperature in centipawns at 2600 Elo; the formula raises it as `TargetElo` gets lower. 0 means the bot always plays the best candidate, at any rating. |
| `BotMultiPV` | 1–32 | How many candidates the bot considers. |
| `BotSeed` | 0–2147483647 | Seed of the bot's randomness. |
| `BookFile` | path | File of the human opening book (§6.4). Empty or `<empty>` means no book. Works only in bot mode (`BotMode` or `UCI_LimitStrength`): while the position is in the book, the bot answers with a book move without searching. |

**Where to get the Syzygy tables.** Download the files from <https://tablebase.lichess.ovh/tables/standard/> (the folders `3-4-5-wdl`, `3-4-5-dtz`, and if you wish `6-wdl`, `6-dtz`) and check them against their SHA-256 list. Sizes: 3–5 pieces about 1 GB, 6 pieces about 150 GB, 7 pieces about 17 TB. Both WDL (`.rtbw`, for the search) and DTZ (`.rtbz`, for choosing the move at the root) are needed. Then: `setoption name SyzygyPath value E:\syzygy`. Without the tables the engine plays as usual; `bench` does not depend on them.

### 4.2 Directly through the protocol

The engine reads commands from stdin and answers on stdout; every line is flushed at once. Every command has an unambiguous final line (`uciok`, `readyok`, `bestmove …`, `<keyword> {json}` or `error {json}`).

```powershell
"position startpos moves e2e4 e7e5`ngo depth 12" | .\build\bin\regence_engine.exe
"position startpos`neval_json" | .\build\bin\regence_engine.exe
"position fen rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3`nanalyze_move move d5e4 depth 10" | .\build\bin\regence_engine.exe
```

Protocol extensions:

| Command | Reply |
|---|---|
| `eval_json [weighted]` | the evaluation broken down by domain and feature |
| `analyse [depth N] [movetime MS] [nodes N] [multipv K] [traces]` | candidates, position complexity, breakdown |
| `analyze_move move <uci> [depth N] [multipv K] [movetime MS]` | the best and the played lines, `delta_trace` for the coach and the tactical motifs of both lines (`motifs`, below), the threat: the opponent's best move if the side to move passed (`threat`) |
| `motifs [moves <moves>...]` | tactical motifs of a line played from the current position (moves in UCI or SAN, the position does not change): hanging piece, fork, pin, skewer, discovered attack and discovered check, double check, removal of the defender, deflection, decoy, trapped piece, mate, back-rank mate, smothered mate, intermezzo, x-ray, overloaded defender. Each motif comes with its ply number, side, move and squares; the exact rules are in ARCHITECTURE §6.7 |
| `set_personality json {...}` | changes the personality on the fly (partial, atomic) |
| `perft N`, `divide N` | position counting (a check of the move generator) |
| `bench [depth N]` | search signature |
| `replay [quiet] startpos moves e4 e5 Nf3` | a game by its moves: for every move UCI, SAN, the position after it and whether it is check, plus the outcome (mate, stalemate, repetition and so on). Moves can be given in SAN or UCI; the current position does not change. With `quiet` every move also has a "quiet position" flag: no check and no profitable captures (the position filter for fitting the evaluation weights, M10). PGN import is built on this command. |
| `book [elo N]` | the moves of the human book in the current position for level N (default `TargetElo`) and how many times they were played; `loaded: false` if no book is loaded |
| `protocol` | protocol version: `protocol {"version":1,"minor":2}`. The SDK checks the major version when it starts the engine and refuses to work with an engine of another major version; minor version 1 means request numbers (below), 2 means tactical motifs (`motifs`). Engines of 0.2.0 have no `minor` field; engines before 1.2 have no `motifs` field in the `analyze_move` reply (`motifs` is then `None` in the SDK). |
| `id <n> <command>` | a request number (0..2^53−1): every JSON reply of this command, `error` and the replies of the search thread included, starts with `"id":n` (`analyze_move {"id":17,...}`); other lines do not change. The SDK numbers its JSON requests and kills the engine on a reply with a foreign number (`EngineError`): the channel is out of sync. A wrong prefix gives `error {"command":"id",...}`, and the command is not run. |
| `see <uci>`, `allocs`, `d` | diagnostics |
| `bot_sample seed <s> draws <n> (weights … \| elo … temperature … complexity … scores …)` | diagnostics: the bot generator's move choice on given data; the tests compare it with the SDK |
| `eval_params [set <i> <mg> <eg> \| reset]`, `eval_coeffs` | the evaluation parameters that can be fitted (material, PSQT, bonuses) and the contribution of each to the evaluation of the current position. Needed for fitting the weights (M10) and for tests; a new engine process always starts with the original values. |

The schemas of all JSON replies are in `ARCHITECTURE.md` §6.

### 4.3 Through the Python SDK

`EngineClient` starts the engine and serialises the commands. The engine path is looked up in this order: an explicit argument → the `REGENCE_ENGINE_PATH` environment variable → `build/bin/` of this repository.

Coach:

```python
import asyncio
from regence_sdk import CoachInterpreter, EngineClient


async def main() -> None:
    async with EngineClient() as engine:
        fen = "rnb1kbnr/ppp1pppp/8/3q4/8/2N5/PPPP1PPP/R1BQKBNR b KQkq - 1 3"
        verdict = await CoachInterpreter(language="en").explain_move(engine, "d5e4", fen)  # depth 12 by default
        print(verdict.summary)  # "Qe4+ is a blunder: 9.6 pawns worse than ..."


asyncio.run(main())
```

Bot:

```python
from regence_sdk import BotSelector, EngineClient, load_profile

async with EngineClient() as engine:
    bot = BotSelector(load_profile("tal_attacker"), seed=7)
    decision = await bot.choose_move(engine, moves=["e2e4", "e7e5"], remaining_s=300, increment_s=2)
    print(decision.san, decision.think_time_s)
```

Main `EngineClient` methods: `go`, `go_infinite` + `stop`, `restart`, `analyse`, `analyze_move`, `motifs`, `eval_json`, `set_option(s)`, `set_personality`, `apply_profile` / `reset_profile`, `new_game`, `bench`, `perft`, `see`. Errors are typed: `EngineError`, `EngineCommandError` (the engine answered `error`), `EngineNotFoundError`. Every read has a timeout (`command_timeout`, default 300 s), so a call never hangs forever.

Bot presets: `regence_sdk/personalities/*.json`; the list is `available_profiles()`.

PGN (`regence_sdk/pgn.py`): read games, have the coach review them and write them back with comments.

From the command line (after `uv sync` the command is available as `regence-coach`):

```powershell
uv run regence-coach games.pgn -o review.pgn                      # every move of every game, depth 12
uv run regence-coach game.pgn --side white > my_moves.pgn         # only White's moves, to stdout
uv run regence-coach game.pgn --lang uk -o annotated.pgn          # comments in Ukrainian
uv run regence-coach games.pgn --jobs 2 -o review.pgn             # games in parallel on 2 engines (default up to 4)
uv run regence-coach game.pgn --elo 1000 -o for_beginner.pgn      # one cause, plain words
```

Every move gets the coach's verdict in English (or Ukrainian with `--lang uk`) and the NAG of the error, and the game gets the tags `WhiteAccuracy`/`WhiteACPL` (and the same for
Black) and a summary sentence before the first move. Exit codes: 0 done, 1 an error in the PGN (with the line number), 2
engine not found.

**Player profile (M18).** `regence-coach profile` reviews all of a player's games and prints where they lose points:
accuracy and errors by game phase (opening up to move 12, endgame once both sides together have no more than
26 pawns' worth of pieces left), by time per move (if the PGN has Lichess clocks `[%clk …]`), which tactics they
allow and miss most often, in which evaluation domains they err, and the three main weaknesses (each occurring at least twice).
Nothing is stored: the profile is computed from the games passed in. In the SDK: `player_profile(coached_games, player)`.

```powershell
uv run regence-coach profile my_games.pgn --player MyNick           # only the moves of player MyNick (by the White/Black tags)
uv run regence-coach profile games.pgn --player MyNick --lang uk      # in Ukrainian
```

Example output (English, the default):

```
Profile of player dev: 4 games, 216 moves, accuracy 95 %, average loss 14 centipawns per move.
Errors: blunders 0, mistakes 1, inaccuracies 2.
Opening: accuracy 96 %, 0 errors in 25 moves.
Middlegame: accuracy 95 %, 2 errors in 89 moves.
Endgame: accuracy 96 %, 1 error in 102 moves.
Main weaknesses:
1. Weak spot: material, 2 errors.
```

Exit code 3: there is no player with that name in any game.

**Training on one's own mistakes (M18).** `regence-coach train` turns every mistake and blunder of the player into
a "find the best move" exercise: a PGN game from the position before the mistake, the moves are the best line, the comment is the coach's
review, and the tags hold `Mistake` (what was played), `Solution` (the best move) and the repetition schedule `Due`/`Interval`/`Reps`.
The file is the whole state, there is no database: running `train` into the same file again adds only new positions (by `FEN`) and
keeps the schedule of the old ones. Repetition follows Leitner boxes: a right answer moves the exercise to 1, 3, 7, 14, 30,
60, 120 days, a wrong one returns it to 1 day. The file opens in any PGN program (the exercises start with `FEN`).

```powershell
uv run regence-coach train my_games.pgn --player MyNick -o training.pgn    # new mistakes are added to the file
uv run regence-coach review training.pgn --list                            # what is due for review today
uv run regence-coach review training.pgn 1 right                           # the answer to the first exercise: right or wrong
```

In the SDK: `regence_sdk.training`: `exercises`, `merge`, `due`, `review`.

**Sparring (M18).** `regence-coach spar` is a game against a bot of your level (`--elo`) from a chosen starting point: from the start, from a position (`--fen`), after a given opening (`--opening "e4 e5 Nf3"`) or from an exercise of the training file (`--exercise training.pgn --number 3`; the side to move is the one of the exercise). The bot is the `club_1400` profile with `TargetElo` = your rating; it plays from the human opening book of that level, then searches (the M17 human model will replace it later). The board and the bot's replies are printed to stderr, moves are typed on stdin (`e4`, `Nf3`, `e2e4`; `resign` resigns, the end of input leaves the game unfinished). After the game the coach reviews your moves after the opening at the level of your rating (§2.3), the totals are printed, and the commented game is written to `-o` or to stdout. Exit code 5: a bad start (an impossible opening move, FEN, no such exercise). In the SDK: `regence_sdk.sparring.Sparring` (`start`, `play`, `resign`, `result`, `pgn`, `review`).

```powershell
uv run regence-coach spar --elo 1200                                   # White from the initial position
uv run regence-coach spar --elo 1500 --color black --opening "e4 c5" -o sicilian.pgn
uv run regence-coach spar --elo 1500 --exercise training.pgn --number 2    # play on from a position of your own mistake
```

**Games from Lichess (M18).** `regence-coach fetch` downloads a player's latest games through the open Lichess API (no
token and no registration; the request holds only the player's name, the only data that leaves the computer). The games
come with `[%clk]` clocks, so the profile sees the time per move too. If Lichess asks to wait (HTTP 429), the command
waits a minute and repeats the request once. Exit code 4: a Lichess error (no such player, no network, rate limit).

```powershell
uv run regence-coach fetch MyNick --max 30 --perf blitz,rapid -o my_games.pgn   # rated only (--casual for all)
uv run regence-coach profile my_games.pgn --player MyNick
uv run regence-coach train my_games.pgn --player MyNick -o training.pgn
```

```python
from pathlib import Path
from regence_sdk import EngineClient, coach_game, parse_pgn, write_pgn

async with EngineClient() as engine:
    game = parse_pgn(Path("game.pgn").read_text(encoding="utf-8"))[0]
    coached = await coach_game(engine, game, side="white")  # depth=12 by default; side=None: moves of both sides
    Path("game_coached.pgn").write_text(write_pgn(coached.game), encoding="utf-8")
```

- `parse_pgn` reads the tags, the main-line moves, `{…}` and `;` comments, NAGs (`$n`, and also `!`, `?`, `!?` and so on)
  and the result. Variations `( … )` are skipped. An error in the file gives `PgnError` with the line number.
- `write_pgn` writes the game in the standard form: move numbers (a number is never separated from its move), lines no longer than 80 characters. After
  `parse_pgn` and `write_pgn` a game without variations does not change.
- Language of the explanations: English by default; `CoachInterpreter(language="uk")` writes in Ukrainian. Only the
  words change: the verdict, the motif and the causes are the same. All phrases live in `regence_sdk/coach_texts.py`, one method per phrase
  for each language. `game_report(coached, language="en")` gives the summary sentences in English.
- `coach_game` keeps the original comments and adds the coach's verdict to every reviewed move (English by default).
  Inaccuracy, mistake and blunder get the NAGs `$6`, `$2` and `$4`, so a GUI shows them as `?!`, `?`
  and `??`. Reviewing one move at depth 10 takes a fraction of a second.
- `replay_game(engine, game)` and `EngineClient.replay(moves, fen)` give the UCI moves and the positions of the game.
- `game_report(coached)` (`regence_sdk/report.py`) is the summary of a reviewed game: for each side the accuracy in
  per cent, the number of inaccuracies, mistakes and blunders, the average loss in centipawns (ACPL) and a sentence
  ("White: accuracy 87 %, 1 blunder, 2 inaccuracies."), plus the three turning points of the game. `report_tags(report)`
  gives the tags `WhiteAccuracy`, `WhiteACPL` and so on, which can be added to the PGN.

**Several engines at once (`EnginePool`).** For a coach server or batch review: the pool keeps *N* engine processes
and hands each one to one caller at a time.

```python
from regence_sdk import EnginePool, EnginePoolFull

async with EnginePool(4, hash_mb=64, command_timeout=30) as pool:
    result = await pool.run(lambda engine: engine.analyze_move("e2e4", depth=12))
    async with pool.acquire() as engine:  # several commands in a row on one engine
        await engine.new_game()
        trace = await engine.eval_json()
```

Before handing it out the engine is checked: if it is not working (crashed, poisoned by a timeout) or does not answer `isready`
within `health_timeout` seconds (default 5), the pool restarts the process (`pool.restarts`). A hung engine costs
one request; the next one gets a healthy engine. No more than `max_waiting` callers can wait for a free engine
(default 4 × size); the next one gets `EnginePoolFull` at once, so the queue does not grow without end, and the
server can answer "busy". The pool does not reset the settings and the personality given to one engine.

## 5. How to test

### 5.1 Mandatory checks before every commit

```powershell
cmake --build build
uv run ruff check --fix .
uv run ruff format .
uv run mypy regence_sdk tests tools
uv run pytest -v
```

Everything must pass without errors or warnings. For C++ changes clang-tidy is required too (§5.4).

### 5.2 pytest

About 1,000 tests, a minute and a half; a built engine is needed. The tests are split into tiers (markers):

| Marker | What it marks | How to run or skip it |
|---|---|---|
| `fast` | set automatically (`tests/conftest.py`) on every test that needs no engine process and is neither `slow` nor `nightly`: about 360 tests in 15 s, no build needed. pre-commit runs this tier before every commit with Python changes | `uv run pytest -m fast` |
| `slow` | stress, soak (10,000 searches), statistical bot tests | `uv run pytest -m "not slow"` |
| `timing` | wall-clock checks meant for a Release build | `uv run pytest -m "not timing"` (for sanitizer or Debug builds) |
| `nightly` | long checks, **not** run by default (`addopts` in `pyproject.toml`): Hypothesis properties on 2,000 new examples, analysis of every move of the test games at depth 10. The nightly workflow runs them (§8) | `uv run pytest -m nightly` |

To test another engine build: `$env:REGENCE_ENGINE_PATH = "path\to\regence_engine.exe"; uv run pytest`.

The Syzygy tests are skipped until the `REGENCE_SYZYGY_PATH` variable is set. The 12 small files they need (about 230 KB, SHA-256 pinned in `tools/pins.py`) are downloaded by `uv run python -m tools.fetch syzygy-test`, which also prints the folder: `$env:REGENCE_SYZYGY_PATH = uv run python -m tools.fetch syzygy-test`. A full tables folder works too.

| File | What it checks |
|---|---|
| `test_smoke.py` | import, versions match everywhere, handshake |
| `test_engine_uci.py` | perft, the UCI loop, `go` limits, time |
| `test_eval_trace.py` | exactness and symmetry of the evaluation, features |
| `test_search.py` | SEE, mates, WAC, MultiPV, TT, no allocations in the search |
| `test_uci_extensions.py` | `analyze_move`, `set_personality`, JSON schemas |
| `test_coach_explanations.py` | classification and the explanations in both languages (English is the default) |
| `test_bot_personalities.py` | softmax, temperature, time, the Tal versus Petrosian style |
| `test_uci_compliance.py` | pondering, options, Chess960, input validation |
| `test_syzygy.py` | the Syzygy options, WDL in the search, DTZ at the root and the 50-move rule, `bench` independent of the tables |
| `test_stress.py` | parallel clients, soak, `bench` |
| `test_match_tools.py` | SPRT statistics, PGN parsing, tools |
| `test_eval_params.py` | evaluation parameters: groups and defaults, the linear model reproduces the evaluation, mirror symmetry of the coefficients, every parameter moves the evaluation by exactly its coefficient, cache reset |
| `test_search_features.py` | search technique switches: every pruning really prunes, singular extensions only from depth 8, no null move without pieces, tactics with any switches, value errors |
| `test_tune.py` | the tuner: the evaluation model, the exact gradient, fitting K, recovering known parameters, coefficients from the engine, the defaults file |
| `test_dataset.py` | the position set for fitting the evaluation: quiet positions, labels by result, seeded sampling, skipping unfinished and broken games |
| `test_lichess.py` | Lichess import without network (a fake reply): request address and parameters, headers without authorisation, the name checked before the request, 404, waiting on 429 and retrying, the `fetch` command and its exit codes |
| `test_training.py` | training: exercises only from the player's mistakes and blunders, tags and moves, reading the file back unchanged, merging by FEN keeping the schedule, repetition boxes, the `train` and `review` commands |
| `test_profile.py` | player profile: game phases, `[%clk]` clocks and the increment from `TimeControl`, time groups, the profile of one player and of all moves, the order of weaknesses (number of errors, then ΔW), one motif per error, texts in both languages, the `regence-coach profile` command and its exit codes |
| `test_cli.py` | the `regence-coach` command line: every game of the file, report tags, the summary sentence, one side to stdout, English comments, error codes |
| `test_report.py` | summary of a reviewed game: the accuracy formula, counting errors, ACPL, turning points, move numbers when the game starts with Black's move, the sentences in both languages, PGN tags |
| `test_properties.py` | Hypothesis properties: mirroring a FEN is an involution, the evaluation is colour-symmetric on random reachable positions, moves survive UCI → SAN → UCI, games survive `write_pgn` → `parse_pgn`, the bot's probabilities sum to 1 and never prefer a worse move, the inverse distribution function is monotonic, the engine and the SDK choose the same candidates. By default the examples are the same on every run; `HYPOTHESIS_PROFILE=nightly` checks 2,000 new examples per property (about a minute) |
| `test_mutate.py` | `tools.mutate`: the mutant catalogue applies to the current tree, a mutant is always rolled back (also on an error), "killed"/"survived"/timeout, the report |
| `test_nightly.py` | the nightly tier (`nightly`): properties with the nightly profile, exactness of `delta_trace` on every move of four test games |
| `test_localci.py` | `tools.localci`: every CI job is either checked by a local step or named with the reason why it does not run here; step selection (`--quick`, `--only`, `--skip`), the static-linking rule, the `perft 5` and `bench` check against the last `Bench:`, the summary and the exit code |
| `test_coach_fixtures.py` | the coach's sample positions "by motif": at every depth from 7 to 12 the same verdict, the same named blow (motif, kind, squares, pieces) and the same main cause; for the only depth-dependent position (g4) only the stable facts |
| `test_coach_levels.py` | coaching by the player's level (`player_elo`): on golden-set positions the same classification, tactics and main cause at every level; a beginner gets one cause in plain words without "outposts" and "pawn structure", a club player two, a strong player three; the 1200 and 1800 boundaries; plain phrases in both languages |
| `test_coach_typical.py` | "typical at your level": the share of moves of the player's band and the strongest band's favourite move from the human book, edge cases (fewer than 30 games, a move outside the book, a player already in the top band, no book), the sentence in the move's summary, nothing without a rating or outside the book |
| `test_sparring.py` | sparring: opening and mate, the bot starts as White and answers every move, an impossible move changes nothing, the same `seed` gives the same bot, resignation and a bad opening, start from an exercise, review of only your moves after the opening at the level of the rating, the `regence-coach spar` command line (PGN to a file and to stdout, code 5) |
| `test_coach_tactics.py` | tactics in the coach's explanations: an allowed fork first in the summary, missed fork and skewer, a hanging queen with the piece named, a back-rank mate next to the mate phrase, an empty list for good moves and for an engine without motifs, phrases in both languages |
| `test_motifs.py` | tactical motifs: the `motifs` command (UCI and SAN, the position does not change, errors with the ply number), the `motifs` field of `analyze_move` (a back-rank mate in the played line, equal lists for the best move), protocol minor version 2, SDK schemas |
| `test_request_ids.py` | request numbers: `id <n>` is repeated as the first field of JSON replies (synchronous, from the search thread, in errors), does not get into other lines or the next command, wrong prefixes; the SDK numbers requests, does not number them for an engine with `minor` 0, and poisons the client on a foreign number in a reply or an error |
| `test_engine_pool.py` | `EnginePool`: parallel work on different processes, a hung (timeout) and a frozen (no answer to `isready`) engine is replaced, one killed while idle too, a command error does not replace the engine, `EnginePoolFull` beyond `max_waiting`, a cancelled waiter leaves the queue, a closed pool, a start-up failure |
| `test_campaign_report.py` | a job's verdict for a PR (SPRT: games, pentanomial, Elo, LOS, LLR, bounds; gauntlet: rating and anchors; an unfinished job), the measurement history, the `verdict` (posts only with `--post --pr`) and `history` commands, LOS |
| `test_pgn.py` | the `replay` command (SAN/UCI, castling, promotions, en passant, outcomes, errors), reading and writing PGN, a game reviewed by the coach |
| `test_motifbench.py` | motif precision (`tools.motifbench`): mapping motifs to Lichess themes, puzzle filter and order, counting only the solver's moves, recall and precision, the set format, the pinned set and agreement with the reference |
| `test_coachbench.py` | coach metrics (`tools.coachbench`): verdict groups, the main cause, the faithfulness rule, computing the three metrics, the gate tolerance, comparing builds, choosing puzzles by theme, independence from the number of processes, the pinned golden set and the reference consistent with it |
| `test_language_policy.py` | language policy: no letter that only Russian has in any tracked file; the coach speaks English and Ukrainian only |
| `test_repo_hygiene.py` | repository order: pre-commit with exact versions (ruff runs from `uv.lock` through `uv run`, no separate version), `.clang-format`, the CI job and Dependabot, `CONTRIBUTING.md` and `SECURITY.md` |
| `test_wheel.py` | the platform wheel (`tools.wheel`): name and tags, the executable bit, `RECORD` with hashes, reproducibility, refusals; finding the bundled engine in the SDK; installing into a clean venv and parsing a PGN without environment variables (`slow`) |
| `test_release.py` | release by tag (`tools.release`): the tag and the three versions, the date in the CHANGELOG, dry-run releases, notes, archive contents, the executable bit, `SHA256SUMS.txt`, reproducibility, the CI job conditions |
| `test_protocol_version.py` | protocol version: the `protocol` reply, recording the version in the client, refusal on another major version and on an engine without the command |
| `test_campaign.py` | SPRT campaign files, chunk bookkeeping, the verdict over all chunks, pins of the 3–5-piece tables |
| `test_book.py` | the opening book: the position key and move codes, the file format and refusing broken files, selecting Lichess games, counting by band, `BookFile` and `book` in the engine, the bot's book moves in proportion to frequency and with a seed, the SDK bot from the book |
| `test_humanlike.py` | how human-like the bot is: the bot's distribution matches the SDK's choice, the Brier score, seeded position sampling with a per-band limit, skipping forced moves, the report and the command line |
| `test_cpp_unit.py` | C++ unit tests of the core (`regence_unit`, doctest): the JSON writer, parsing commands, UCI/SAN moves and FEN, search features, `set_personality`, SEE, evaluation symmetry, TT replacement, perft, the opening book, the bot sampler, `analyze_move`, the rules of every tactical motif on constructed positions and their colour symmetry |
| `test_cpp_selftest.py` | the core as a library: every evaluator and search has its own evaluation parameters, two searches with different parameters run in parallel without disturbing each other (`regence_selftest`) |
| `test_docs.py` | this document mentions every option, command and CI job |

### 5.2.1 Mutation testing (`tools.mutate`)

Do the tests notice an error in the code? `tools/mutate.py` keeps a catalogue of meaningful mutants: an exact replacement of one piece of code (the TT replacement boundary, the sign of `delta_trace`, parsing `0-0`, the complexity formula, the coach's blunder threshold, the protocol version check and so on) and the check that must fail (`regence_unit` and/or chosen pytest files). A mutant is "killed" if the check failed or ran out of time; it "survived" if everything passed, which means the tests miss something. The original file is always restored, Ctrl+C included.

```powershell
uv run python -m tools.mutate list                       # the catalogue
uv run python -m tools.mutate check                      # every mutant applies to the current code (fast, no build)
uv run python -m tools.mutate run --report mutation.md   # a full run, 2–5 minutes (C++ mutants rebuild the engine)
uv run python -m tools.mutate run --only delta-sign json-comma
```

Exit code: 0 all killed, 1 there are survivors, 2 a catalogue error. The nightly workflow runs the full set and, if there are survivors, opens (or extends) an issue with the list. mutmut and mull are not used: mutmut does not work on Windows, and mull needs Clang plugins that MinGW does not have; besides, a short meaningful catalogue does not drown in thousands of equivalent mutants. When the code a mutant is tied to changes, `test_mutate.py` (tier `fast`) says at once which mutant no longer applies.

### 5.2.2 Code coverage

Python (the SDK and `tools/`, including the commands the tests run as subprocesses):

```powershell
uv run pytest --cov --cov-report=term --cov-report=html:coverage-python.html
```

The threshold is `fail_under` in `pyproject.toml` (now 78 %: the first measurement in CI Linux on 2026-11-28 gave 78.6 %, on Windows 77.6 %; SDK 94–100 %). The CI Linux job runs pytest with `--cov` and fails below the threshold; the report is the `coverage-python` artifact. The threshold only goes up.

The C++ core (gcov + gcovr), in a separate build folder:

```powershell
cmake -B build-cov -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_CXX_COMPILER=g++ -DREGENCE_COVERAGE=ON
cmake --build build-cov
.\build-cov\bin\regence_unit.exe
uvx --from gcovr==8.8 gcovr -r . --filter core/ build-cov
```

The full measurement of the core (pytest against the instrumented engine) is done by the nightly job on Linux; the report is the `nightly-coverage` artifact. The job fails if less than 90 % of the core's lines are covered (the first measurement on 2026-11-28: 92.8 % of lines, 93.6 % of functions, 65.8 % of branches). The threshold only goes up. It cannot be measured this way on Windows: the tests run several engine processes at once, MinGW does not lock the `.gcda` files, and gcov gets corrupted (negative) counters; from one process (`regence_unit`) the report is correct.

### 5.3 The `bench` signature

`bench` is a functional "the tree did not change" check. Refactoring, speed-ups and edits outside the search **must not** change it. A change to search or evaluation changes it; the new value is written as the last line of the commit message: `Bench: 247731`. `tools/build.py` and CI check against this line.

### 5.4 Static analysis

```powershell
uvx --from clang-tidy==23.1.4 clang-tidy -p build --extra-arg=--target=x86_64-w64-windows-gnu core/src/*.cpp
```

Warnings count as errors; the set of checks is in `.clang-tidy`.

### 5.5 Fuzzing

```powershell
cmake -B build-fuzz -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++ -DREGENCE_FUZZ=ON
cmake --build build-fuzz
.\build-fuzz\bin\fuzz_json.exe -runs=2000000 -seed=1 fuzz\corpus\json
.\build-fuzz\bin\fuzz_uci.exe -runs=20000 -seed=1 fuzz\corpus\uci
```

Every input that ever crashed or hung a target lies in `fuzz/corpus/` as `regression_*` and is replayed on every run.

### 5.6 Games with pondering, as in a GUI

```powershell
uv run python -m tools.gui_games --engine build\bin\regence_engine.exe --games 100 --ponder mixed --concurrency 4
```

The script plays the part of a GUI: it keeps real clocks, sends `go ponder` / `ponderhit` / `stop` and checks every move. It looks for time losses and illegal moves.

### 5.7 Quality of the coach's explanations (`tools.coachbench`)

The coach is measured the same way as strength: with a fixed set of positions and three numbers (ARCHITECTURE.md §11).

**The golden set** `tests/data/coach_golden.json`: about 500 judged moves:
- moves from Lichess puzzles (the puzzle database, CC0): the player's move in a real game after which the tactic appeared (fork, pin, mate in 1–2 and so on, 25 per theme);
- positions from the coach tests (`test_coach_explanations.py`);
- human moves from rated Lichess games: quiet positional inaccuracies and mistakes, and good moves.

Every move has a reference verdict: an analysis at depth 20. The set is built once and committed; a test pins its SHA-256.

**Three metrics** (the verdict is a group: blunder / mistake / inaccuracy / good move; the main cause is the coach's first cause):

| Metric | What it means |
|---|---|
| stability | the verdict and the main cause are the same at depths 12, 14 and 16 |
| faithfulness | the main cause explains at least half of the loss (`−delta_trace[cause] ≥ 0.5 · delta_cp`) at depth 12 |
| agreement | the verdict at depth 12 (the coach's default) matches the reference |

Since 28.11.2026 the coach searches at depth 12 by default (it was 10): agreement with the reference 77.9 % → 88.8 %, stability 58.6 % → 65.5 %, faithfulness 85.1 % → 80.4 % (now over 332 positions instead of 295: depth 12 sees more mistakes). A move analysis takes about 3.5 times longer (median 77 → 258 ms); `--depth 10` can still be given.

```powershell
uv run python -m tools.coachbench run                     # Explain: stability S %, faithfulness F %, agreement A % (N positions)
uv run python -m tools.coachbench run --check tests/data/coachbench_baseline.json   # the whole set, about 16 minutes
uv run python -m tools.coachbench run --subset ci --check tests/data/coachbench_baseline.json   # as in CI, about 3 minutes
uv run python -m tools.coachbench run --write-baseline tests/data/coachbench_baseline.json
uv run python -m tools.coachbench run -o a.json           # results per position
uv run python -m tools.coachbench compare a.json b.json   # two builds: where the verdict or the cause changed
uv run python -m tools.humanlike sample https://database.lichess.org/standard/lichess_db_standard_rated_2025-01.pgn.zst `
    -o .cache/humanlike/positions4000.jsonl --per-band 4000                  # 16,000 human moves
uv run python -m tools.coachbench build --games .cache/humanlike/positions4000.jsonl   # rebuild the set (about an hour)
```

A run takes about 16 minutes on 4 engine processes (depth 16 is the most expensive) (`--jobs`, default up to 4). Before every analysis the engine gets `ucinewgame`, so the result does not depend on the number of processes.

**Precision of the tactical motifs (`tools.motifbench`, M16).** The set `tests/data/motif_puzzles.json` is the first 3,000 puzzles of the Lichess database (CC0) with the same filter, with all their themes and the whole solution line. The command runs every line through `motifs` and compares the motifs found with the Lichess themes: recall is the share of tagged puzzles where the motif is found, precision the share of found ones where the puzzle is tagged. There is no search; a run takes seconds. The table is in ARCHITECTURE §11.4; the Lichess themes are incomplete (a classic back-rank mate is often tagged only `mate`), so precision against them is a lower bound.

```powershell
uv run python -m tools.motifbench run                     # a recall and precision table by motif
uv run python -m tools.motifbench run --write-baseline tests/data/motifbench_baseline.json   # after changing the rules
uv run python -m tools.motifbench build                   # rebuild the set from the Lichess puzzle database
uv run python -m tools.motifbench run --analyze-depth 10  # the same, but the engine finds the line itself (analyze_move), about 40 s
```

`tests/test_motifbench.py` fails when the numbers differ from `tests/data/motifbench_baseline.json`: a change of the motif rules is always deliberate.

**The gate.** `tests/data/coachbench_baseline.json` holds the results of `master`. CI (the Linux job) checks only the `--subset ci` subset: every sample position and every fifth puzzle and game position, 107 of 507, about 3 minutes instead of 16. Every position is analysed after `ucinewgame`, so its result does not depend on the others, and the subset is compared with the same positions of the full reference; a subset cannot be written as the reference. CI fails if a metric dropped by more than 2 points or the set differs from the one the reference was measured on, and it lists the positions where the verdict or the cause changed. A commit that changes search or evaluation re-measures the reference (`--write-baseline`), commits it and writes an `Explain: …` line under `Bench:` in the message.

## 6. How to measure strength

Strength is judged **only by games**: node counts and speed do not tell whether the engine plays better.

| Command | What it does |
|---|---|
| `uv run python -m tools.match sprt --base <ref> --dev <ref>` | SPRT: plays games until it is clear whether `dev` is stronger. `--tc stc` (8 s + 0.08 s) or `ltc` (40 s + 0.4 s); `--bounds gainer` [0, +5] Elo for improvements or `nonreg` [−5, 0] for "did not get worse". |
| `uv run python -m tools.match gauntlet --engine <ref>` | A match against Stash engines with a known CCRL Blitz rating: an estimate of the absolute rating. |
| `uv run python -m tools.match verify <games.pgn> --engine <name>` | Recompute the statistics from a finished PGN. |
| `uv run python -m tools.build <ref>` | Build any commit in a separate folder (`.cache/worktrees/`) with release flags and check its `bench`. |

Details:

- Both sides of a match are built from commits (`tools/build.py`), so **the change must be committed** before the SPRT. If the commit message has no `Bench:` line (for example, a documentation-only commit), pass the value explicitly: `--base-bench` / `--dev-bench` or `--expect-bench`.
- `--dev-option NAME=VALUE` and `--base-option NAME=VALUE` (repeatable) set UCI options for one side. This is how the same commit is compared with different settings, for example with and without tables: `--base <ref> --dev <ref> --dev-option SyzygyPath=E:\syzygy --bounds nonreg`. The options are recorded in `summary.json`. Whether a single search technique is still needed can be checked without a rebuild: `--base <ref> --dev <ref> --dev-option SearchFeatures=all,-se --bounds nonreg`.
- `--concurrency` is how many games run at once. On a machine with 6 cores and 16 GB use 4: under heavier load background matches have already been killed by a lack of memory.
- Results: `.cache/matches/<time>-<kind>-<commits>/`: `games.pgn`, `fastchess.log`, `summary.json` (Elo, 95 % interval, LLR, verdict and a cross-check with the fastchess verdict).
- fastchess, the opening books and the anchor engines are downloaded and built automatically into `.cache/`; every file is checked by SHA-256.
- An SPRT takes from half an hour (a large gain) to many hours (a gain of a few Elo).

### 6.1 Batch runs on another computer (`tools.campaign`)

Long SPRTs (hours and days) are not run on the developer's laptop: sleep, a reboot or a lack of
memory interrupt them. The list of SPRTs needed lies in a campaign file `tools/campaigns/<name>.json`, and
`uv run python -m tools.campaign run` plays it on any free computer. Only `git` and `uv` are needed
(`winget install astral-sh.uv`). No compiler is needed: ready engines lie on the `sprt-engines` branch, their SHA-256
is recorded in the campaign file, and the `bench` of every binary is checked before play. If a binary is missing, a
compiler is needed: the engine is built from source, as in `tools.build`.

One line for PowerShell: it clones the repository or updates the clone and plays every campaign of `tools/campaigns/` in name order: finished jobs are skipped, interrupted ones continue. A new campaign is simply added as a file and plays after the old ones.

```powershell
if (Test-Path regence-engine) { git -C regence-engine pull -q } else { git clone -q https://github.com/TonkoshkuraMisha/regence-engine.git }; cd regence-engine; uv run python -m tools.campaign run
```

- **An interruption does no harm.** Every job is played in chunks of 200 pairs (400 games). Every chunk has its own
  fastchess run and its own openings seed. To continue, run the same line again. The complete pairs of an interrupted chunk
  are counted; at most one incomplete chunk is lost.
- **The verdict** is computed by `tools/sprt.py` after every chunk over all pairs of the job (the same bounds and α = β = 0.05 as
  `tools.match sprt`). A job ends on H0, H1 or the `max_games` limit (default 80,000 games,
  verdict `inconclusive`).
- **Results** are committed to the `sprt-results` branch and pushed after every chunk: `<campaign>/status.json`
  (the progress of all jobs), and when a job ends also `<job>.json` (pentanomial, Elo, 95 % interval, LLR, verdict) and
  `<job>.pgn.gz`. To look from any clone: `git fetch origin sprt-results` and
  `git show origin/sprt-results:<campaign>/status.json`. If the push fails, everything stays in
  `.cache/campaigns/<campaign>/`. The `--no-push` switch keeps the results only there.
- `--concurrency N`: how many cores to use (default: physical cores minus one). A job with `Threads=4` plays
  4 times fewer games at once.
- In job options `{repo}` is replaced by the clone root, for example `BookFile={repo}/regence_sdk/books/human.rgbook`.
  The campaign's `files` field pins such files by SHA-256: with other contents the campaign does not start.
  A gauntlet with `"openings": "startpos"` plays every game from the initial position, so that the bot opens the game from the
  human book. Drafts waiting for a decision lie in `tools/campaigns/drafts/` and are not played.
- `--syzygy <folder>`: use tables that are already downloaded. Without it, for jobs with `SyzygyPath={syzygy}` the
  3–5-piece tables (290 files, about 1 GB, SHA-256 in `tools/syzygy_345.json`) are downloaded from Lichess into
  `.cache/syzygy-345`.
- `uv run python -m tools.campaign status`: the local progress of a campaign. The verdict is taken at the end of a
  200-pair chunk, so `done` appears only after it; when the count inside a chunk still being played has already crossed a
  bound, the verdict is shown with a question mark (`running  H1?`): the chunk can still take it back.
- `uv run python -m tools.campaign results`: on any clone fetches the `sprt-results` branch and prints a summary of all
  campaigns: verdicts, Elo with its interval, LLR, gauntlet ratings.
- `uv run python -m tools.campaign verdict --campaign <name> --job <id> [--pr N --post]`: the result of one job in
  Markdown for a pull request: the verdict, games and pairs, pentanomial, Elo with its 95 % interval, LOS, LLR and the SPRT bounds
  (for a gauntlet the rating and the anchor table), the dev/base commits from the campaign file. Without `--post` it only prints; with
  `--post --pr N` it posts a comment on the PR through `gh` (a public action, only by the owner's decision), so that a search
  or evaluation PR is merged on a recorded verdict.
- `uv run python -m tools.campaign history -o docs/MEASUREMENTS.md`: the history of all published measurements as one
  table, new campaigns on top. The file is generated; nobody edits it by hand.
- **How to prepare a new campaign** (on the developer's machine). A draft is written: a campaign file whose jobs
  refer to branches or commits and which has no `engines` section:

  ```json
  {"name": "2026-11-24", "jobs": [{"id": "x-gainer", "title": "...", "base": "master", "dev": "my-branch", "bounds": "gainer"}]}
  ```

  Then `uv run python -m tools.campaign prepare draft.json --push`. The command builds portable binaries,
  checks their `bench` (by the commit's `Bench:` line or by the `"benches": {"ref": n}` map in the draft), writes
  `tools/campaigns/<name>.json` and commits the missing binaries to `sprt-engines` (with `--push` it pushes them too). The campaign
  file still has to be committed and pushed to master. A job that turns bot mode on (`BotMode=true` or
  `UCI_LimitStrength=true`) with a `Temperature` of 0 (set in its options or the engine's default) is refused:
  such a bot plays the best move at every `TargetElo`.
- Besides SPRTs a campaign can run gauntlets (`"kind": "gauntlet"`): one commit with its own options plays against
  Stash anchors of known rating until `pairs` pairs (default 200) have been played against each. This is how the
  absolute rating of master or of a bot is measured (`"options": ["BotMode=true", "TargetElo=1600"]`). The anchors are taken from the
  `sprt-engines` branch (`anchor-<name>.exe`, if the campaign pins them) or built from source with a C compiler.
- While a campaign runs, Windows does not go to sleep.

### 6.2 The position set for fitting the evaluation (`tools.dataset`)

```powershell
uv run python -m tools.dataset build
```

The command collects "quiet" positions from played games (by default every `games.pgn` in `.cache/matches/` and `.cache/campaigns/`)
and labels each with the game's result for White: 1.0, 0.5 or 0.0. A quiet position is one with no check
where a neutral quiescence evaluation finds no profitable capture. The result is `.cache/dataset/positions.txt`, one
`<FEN> | <label>` per line. Next to it lies `positions.json` with counters: games, unfinished, with errors, candidates,
positions, duplicates.

- `--per-game N`: at most N positions from one game (default 10).
- `--skip-plies K`: skip the first K plies (default 8).
- `--seed S`: the sampling seed. The same files with the same seed give the same set.
- `--pgn <file or mask>`: your own sources; the switch can be repeated. Compressed `.pgn.gz` files are read too, for example games from the campaign results branch (`git show origin/sprt-results:<campaign>/<job>.pgn.gz > file`).

This set is the input for fitting the evaluation weights with the Texel method (M10). 42 thousand games are processed in about
10 minutes on one core.

### 6.3 Fitting the evaluation weights (`tools.tune`)

The Texel method: fit all 429 evaluation parameters (material, PSQT, bonuses of pawn structure, king, threats and
so on) so that the evaluation of a position predicts the game result better.

```powershell
uv run python -m tools.dataset build   # 1. positions from games (§6.2), ~10 minutes
uv run python -m tools.tune coeffs     # 2. the contribution of every parameter to the evaluation of every position, ~1–2 minutes
uv run python -m tools.tune fit        # 3. the fit, result in .cache/dataset/tuned.json
uv run python -m tools.tune apply      # 4. write the result to core/src/eval_params_default.inc
```

- The default evaluation values live only in `core/src/eval_params_default.inc`. It is a generated file; nobody
  edits it by hand. `tools.tune apply --from-engine` overwrites it with the values of the built engine.
- `fit` first fits the scale coefficient K, then optimises all parameters at once (Adam, default
  2,000 epochs). About 10 % of the positions take no part in the fit: they show whether the evaluation is overfitted to the set. The output
  has the error on the training and the held-out positions before and after the fit.
- `--l2 λ` pulls the parameters towards their original values. Without it rare features (a square where the king stands in
  a few hundred positions) get extreme values, which the search then uses in unusual positions.
- After `apply` rebuild the engine: `bench` changes. New weights are accepted only by SPRT: build a commit
  with a `Bench:` line and add a job to a campaign (§6.1). The coach's texts will have to be re-checked too: they
  depend on the evaluation breakdown.
- For experiments the parameters can be changed without a rebuild: `eval_params set <index> <mg> <eg>` (§4.2).

### 6.4 The human opening book (`tools.book`)

The book is a compact file: for the positions of the first 16 plies, which moves players of every level made and how many
times. It is built from the open Lichess game database (CC0 licence, https://database.lichess.org). The levels are given by
lower rating bounds, default `1000,1400,1800,2200`: below 1400, 1400–1799, 1800–2199 and from 2200. A move
counts for the level of the player who made it.

```powershell
# A month of the database in .pgn.zst is read as a stream: exactly as much is downloaded as --max-games needs.
uv run python -m tools.book build https://database.lichess.org/standard/lichess_db_standard_rated_2025-01.pgn.zst `
    -o regence_sdk/books/human.rgbook --max-games 1000000
uv run python -m tools.book info regence_sdk/books/human.rgbook   # levels, positions, moves
```

- Rated standard chess games from the initial position are taken, no faster than blitz: base plus 40
  increments of at least 180 seconds (`--min-seconds`). Bullet and games without a time control are skipped.
- The engine itself replays the moves of a game (the `replay` command), so the positions in the book are exactly those the engine sees.
- A move enters the book if it occurred at least 5 times at its level (`--min-count`). To have enough memory for
  millions of games, moves seen once are dropped every 200,000 games (`--prune-every`).
- A source can be a `.pgn`, `.pgn.gz`, `.pgn.zst` file or the URL of such a file; there can be several sources.
- The repository and the wheel hold a ready book `regence_sdk/books/human.rgbook` (3.8 MB): the first 2 million games
  of the January 2025 database, the command above with `--max-games 2000000`, about 10 minutes to build. Example: in the initial
  position players below 1400 play e4 in 67 % of games, from 2200 e4 49 %, d4 31 %.
- The file format and the position key are described in `ARCHITECTURE.md` §5.6. The SDK loads the file `regence_sdk/books/human.rgbook`
  itself (`EngineClient(book=True)`, the default). `EngineClient(book=False)` means no book,
  `EngineClient(book=path)` another file. The SDK bot (`BotSelector.choose_move`) plays from the book while the position is in it and
  the profile does not switch it off with `"book": false`. The book decision is visible in `BotDecision.source` (`"book"` or `"search"`).
- For the engine in a GUI or a gauntlet the book is switched on with the `BookFile` option together with `BotMode`.
- Which Lichess level corresponds to `TargetElo` will be decided by calibration (M11). For now the book level is chosen directly
  by `TargetElo`, and Lichess ratings are noticeably higher than FIDE ratings for the same players.

### 6.5 How human-like the bot is (`tools.humanlike`)

We take positions from Lichess games after the opening book and look at the probability with which a bot with a given `TargetElo`
would play the same move the human made. This measures how alike individual moves are, not strength: only games
show strength.

```powershell
uv run python -m tools.humanlike sample https://database.lichess.org/standard/lichess_db_standard_rated_2025-01.pgn.zst `
    -o .cache/humanlike/positions.jsonl --per-band 1000      # seconds: reads about 20,000 games
uv run python -m tools.humanlike measure .cache/humanlike/positions.jsonl -o .cache/humanlike/report.json   # ~2 minutes
```

- Every position is analysed once by a neutral engine (depth 8, MultiPV 6). Only the choice among the candidates
  depends on `TargetElo`, so all bot levels are judged from one analysis.
- In the table: `engine` is how often the human move matches the engine's best move; `coverage` how often it is among the
  candidates (no bot can rise above this); `match E` the probability that a bot of level E plays the human
  move; `brier E` the Brier score of the bot's distribution (lower is better). Matching is always highest for the
  "coldest" bot, so the most human-like level (`best_elo`) is chosen by Brier: it rewards exactly the spread
  humans have.
- The first measurement (4,000 positions, 23 November 2026):

| Lichess level | engine | in MultiPV 6 | match for bot 800 / 1600 / 2400 | best `TargetElo` by Brier |
|---|---|---|---|---|
| below 1400 | 34.5 % | 75.3 % | 19.6 / 27.5 / 32.5 % | 1200 |
| 1400–1799 | 39.6 % | 76.7 % | 20.1 / 28.4 / 35.7 % | 1600 |
| 1800–2199 | 42.7 % | 80.8 % | 20.0 / 30.1 / 39.0 % | 1600 |
| from 2200 | 41.7 % | 81.7 % | 19.9 / 29.4 / 38.6 % | 1600 (2000 almost the same) |

  The bot model changes the spread of moves with `TargetElo` much more strongly than the spread changes for humans of different ratings.
  This is the input for fitting the temperature formula (M11).

## 7. How to develop

The full rules are in `CLAUDE.md`. The short loop for any task:

1. Find the task in `TODO.md` and read the relevant section of `ARCHITECTURE.md`. If a contract changes (protocol, schema, formula), update `ARCHITECTURE.md` first.
2. Write a test that fails for the right reason.
3. Implement it completely: no `TODO`, stubs or commented-out code.
4. Run the checks of §5.1 (plus clang-tidy for C++).
5. Tick the task `[x]` in `TODO.md` with evidence: test counts, `bench`, match results.

Changes to search and evaluation:

1. A separate branch from `master` for every change.
2. A commit with a `Bench: <n>` line.
3. An SPRT against the parent: `tools.match sprt --base <parent> --dev <commit>`.
4. Accepted (H1): the result is recorded in `TODO.md` and the branch is merged into `master`. Rejected (H0): the change is not merged.
5. After a search change run the coach tests: its explanations depend on the search lines (see §10).

C++ code is only our own or MIT-compatible. The code of Stockfish and other GPL projects may be neither copied nor paraphrased; well-known ideas (PVS, LMR, SEE and so on) may be used if written from scratch.

## 8. CI

The workflow `.github/workflows/ci.yml` runs on every push to `master`, on every pull request and on every `v*` tag. Jobs:

| Job | What it checks |
|---|---|
| Windows (MinGW-w64 GCC, static) | a portable build, system DLLs only, ruff, mypy, the whole pytest (with the Syzygy test tables), short fuzzing, the platform wheel with the engine (`win_amd64`) and the sdist, a wheel check in a clean venv |
| Linux (manylinux_2_28, GCC 14) | the same on Linux; the binary depends only on glibc ≤ 2.28; the platform wheel `manylinux_2_28_x86_64`; Python coverage with a threshold (`coverage-python`, §5.2.2); the coaching quality gate (`tools.coachbench`, §5.7) |
| Linux ASan + UBSan (GCC) | `bench` under the sanitizers equals the last `Bench:` in the history, then pytest without `slow` and `timing` |
| Fuzzing (libFuzzer + ASan/UBSan, Clang) | fuzzing the JSON parser (2 min) and the command handler (4 min) |
| clang-tidy 23.1.4 | static analysis of `core/src` and `fuzz/` |
| Pre-commit (format, whitespace, line endings) | `pre-commit run --all-files`: ruff, clang-format 23.1.5, trailing whitespace, end of file, LF |
| Release (tag v*) | only for a `v*` tag and only if all six jobs above are green: versions and CHANGELOG check, archives, `SHA256SUMS.txt`, GitHub release (§9) |

The workflow `.github/workflows/nightly.yml` runs once a week (Sunday, 02:17 UTC) on `master` and by hand (Actions → Nightly → Run workflow). Not every night: one run costs about 76 Actions minutes, and a daily one would eat more than the 2,000 minutes a month of a private repository's plan. Commits that change only documentation (`*.md`, `docs/`) do not start CI: the local pre-commit hook checks them. Jobs:

| Job | What it checks |
|---|---|
| Nightly tests and mutation testing (Linux, GCC) | the `nightly` tier (properties on 2,000 examples, analysis of every move of the test games), then `tools.mutate run`; with surviving mutants it opens or extends the issue "Nightly mutation testing: surviving mutants", the report is the `nightly-mutation-report` artifact |
| Nightly coverage (core with gcovr, SDK and tools with pytest-cov) | a build with `REGENCE_COVERAGE=ON`, pytest against it (without `timing`), coverage reports of the core (gcovr) and Python: the `nightly-coverage` artifact (§5.2.2) |
| Nightly fuzzing (30 min, libFuzzer + ASan/UBSan) | the same fuzzing as in CI, but 30 minutes instead of 7; inputs found are the `nightly-fuzz-artifacts` artifact (they go into `fuzz/corpus/` as `regression_*`) |

The ready binaries, the platform wheels (engine inside) and the sdist of every run are available as the `regence-windows` and `regence-linux` artifacts on the run's page in GitHub Actions.

**CI without GitHub Actions.** When the Actions minutes have run out (a private repository: 2,000 minutes a month) or the workflow is disabled (`gh workflow disable CI`), the same checks run on one's own machine with one command:

```powershell
uv run python -m tools.localci            # every step, about 10 minutes
uv run python -m tools.localci --quick    # build, smoke, ruff, mypy, pytest: about 3 minutes
uv run python -m tools.localci --list     # the steps and the CI jobs they replace
uv run python -m tools.localci --only clang-tidy fuzz    # or --skip coachbench
uv run python -m tools.localci --linux    # plus the Linux CI jobs in Docker
```

Steps: `build` (configures `build/` if it is missing, and builds), `static-link` (only `KERNEL32` and UCRT, Windows), `smoke` (`uciok`, `readyok`, `perft 5` = 4,865,609, `bench` equal to the last `Bench:` in the history), `ruff`, `format`, `mypy`, `pytest` (the default tier, together with the C++ unit tests and the wheel check in a clean venv), `coachbench` (the coaching quality gate), `fuzz` (three targets with as many runs as in CI), `clang-tidy` (`core/src` and `fuzz/`), `pre-commit`. A step after a failed one is not skipped (except everything after a failed build); the output of each goes to `.cache/localci/<step>.log`, and the summary has a table and the tail of the log of the failed steps. If `g++`, `cmake` or `ninja` are not on PATH, the WinGet paths from CLAUDE.md §1 are added. With `--linux` (Docker Desktop needed) three steps are added that run the Linux CI jobs in containers on a copy of the working tree with the same commands (`tools/localci_linux.sh`): `linux`, the CI image `quay.io/pypa/manylinux_2_28_x86_64`: a portable build, dependencies only on glibc ≤ 2.28, smoke, pytest with the coverage threshold; `sanitizers`, Ubuntu 24.04 and GCC: a build with ASan + UBSan, `bench` under the sanitizers, pytest without `slow` and `timing`; `libfuzzer`, Ubuntu 24.04 and Clang: three libFuzzer targets with ASan/UBSan, 2 + 4 + 1 minutes. The Ubuntu image (`regence-localci:ubuntu-24.04`) is built once, the uv cache is kept in the Docker volume `regence-localci-uv`, and the sanitizer logs and the inputs found by the fuzzer are copied into `.cache/localci/<step>/`. Before it starts, every Docker step asks `docker info`: if Docker is not installed or Docker Desktop is not running (the daemon does not answer), the step fails at once with a clear message ("the Docker daemon is not running: start Docker Desktop…") instead of a `docker run` error about `dockerDesktopLinuxEngine`; start Docker Desktop, wait until `docker info` answers, and repeat. The container is named `regence-localci-<step>`; if a run was interrupted, the leftover container is removed before the next one (by hand: `docker rm -f regence-localci-sanitizers`). The `linux` and `sanitizers` steps need about 8 GB of memory for Docker: on a laptop with 16 GB `sanitizers` did not fit, so `--linux` is better run on a machine with memory to spare. Only the release (a `v*` tag on GitHub) is not checked. `tests/test_localci.py` fails if `ci.yml` gets a job that is neither among the steps nor in the "not here" list.

## 9. How to release a version

CI publishes the release on a tag, from the artifacts of the same green run; local builds never get into a release.

**Which number to choose** (semantic versioning; `CHANGELOG.md` follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)):

| Change | Version |
|---|---|
| an incompatible change of the protocol (the `protocol` major version) or of an SDK reply schema, a removed command or option | major `X` (before 1.0: minor `Y`) |
| a new command, engine option, reply field, `tools.*` tool, protocol minor version (like request numbers in 1.1) | minor `Y` |
| a fix without an interface change | patch `Z` |

Every user-visible change goes at once into the `[X.Y.Z] — unreleased` section of `CHANGELOG.md`; at release time the section gets a date (step 2).

1. **Version number**: the single source is the `VERSION` file (one line `X.Y.Z`); CMake takes the project version and the engine's `id name` from it. Next to it `pyproject.toml` (`version`) and `regence_sdk/__init__.py` (`__version__`) have to be raised by hand: the `uv_build` backend cannot read the version from a file. The test `test_versions_are_consistent` and `tools.release check` do not let a partly updated version be committed or released.
2. **README**: the current rating (a fresh gauntlet) and the command to reproduce it.
   **CHANGELOG.md**: the version section gets a date instead of "unreleased", `## [X.Y.Z] — YYYY-MM-DD`; this section becomes the release notes.
3. Check locally: `uv run python -m tools.release check vX.Y.Z`. The command names every version mismatch and a CHANGELOG section without a date.
4. A `Release X.Y.Z` commit, push to `master`, wait for green CI.
5. A tag on this commit: `git tag -a vX.Y.Z -m "regence-engine X.Y.Z"` and `git push origin vX.Y.Z`.

CI does the rest. The tag runs every job again; the `Release (tag v*)` job starts only if all of them are green, and it:

- runs `tools.release check` once more (the tag, the three versions, the date in the CHANGELOG);
- builds `regence_engine-X.Y.Z-windows-x86_64.zip` and `regence_engine-X.Y.Z-linux-x86_64.tar.gz` (the binary + `LICENSE` + `THIRD_PARTY_NOTICES.md`; in the Linux archive the binary has the executable bit), copies both platform wheels (`win_amd64`, `manylinux_2_28_x86_64`) and the sdist, computes `SHA256SUMS.txt`. The archives are reproducible: the same files give the same checksums;
- writes the notes: the version section of `CHANGELOG.md` and the system requirements (`tools.release notes`);
- for a public repository adds signed build provenance (`actions/attest-build-provenance`; for a private repository without GitHub Enterprise the step is skipped);
- creates the release `gh release create vX.Y.Z` with these files.

**A trial release.** A tag `vX.Y.Z-rc.N` (or `-alpha.N`, `-beta.N`) goes the same way, but the CHANGELOG section may have no date, the release is marked pre-release, and the archive names include `X.Y.Z-rc.N`. This is how the whole pipeline is checked before the real tag. A failed trial release is deleted: `gh release delete vX.Y.Z-rc.N --cleanup-tag`.

If the `Release (tag v*)` job failed, no release is created: fix the cause in `master`, delete the tag (`git push origin :refs/tags/vX.Y.Z`, `git tag -d vX.Y.Z`) and put it on the fixed commit.

The SDK is not published on PyPI yet.

System requirements of the release binaries: an x86-64 processor with AVX2; Windows 10+; Linux with glibc ≥ 2.28 (Ubuntu 20.04+, Debian 10+, RHEL 8+). For older systems, build from source.

**A wheel with the engine.** `uv build` gives a pure Python wheel (`py3-none-any`), and `tools.wheel` (`uv run python -m tools.wheel <wheel> <engine> <platform> -o dist [--remove-pure]`) adds the portable binary `regence_sdk/bin/regence_engine[.exe]` to it and changes the tag to `py3-none-win_amd64` or `py3-none-manylinux_2_28_x86_64`. It takes exactly the binary that the CI job has already built and checked (static libraries, glibc ≤ 2.28), so there is no second build. The result is reproducible. `EngineClient` looks for the engine in this order: an explicit path, `REGENCE_ENGINE_PATH`, the engine from the wheel, `build/bin/`. The CI jobs install the wheel into a clean venv without environment variables and review a PGN through `regence-coach`.

## 10. How to deploy to production

The project has no ready server or Docker image: the product is an engine and a Python library that are built into your application.

**Installing on a server:**

```bash
pip install regence_engine-X.Y.Z-py3-none-manylinux_2_28_x86_64.whl     # or uv add; the engine is already inside
# your own engine (for example, a build for your processor) is plugged in with a variable:
export REGENCE_ENGINE_PATH=/opt/regence/regence_engine
```

**Recommendations for a service (a coach or bots for users):**

- **One engine process per concurrent session**, or a process pool. One `EngineClient` runs commands strictly in turn (`asyncio.Lock`), so one client shared by all users becomes a bottleneck.
- **Memory**: a process takes about 20–30 MB plus `Hash`. For analysing one position 16–32 MB is enough.
- **CPU**: a search to depth 10–12 usually takes a fraction of a second per core. Limit `depth` or `movetime` instead of relying on speed.
- **Timeouts and recovery**: catch `EngineError`. If a reply was not read to the end (a timeout, a cancelled task, an engine crash), the client kills the process at once and then throws `EngineError` with the original cause on any command. So a late engine reply never gets into the next request. Recovery: `await client.restart()` (a new process with the constructor's settings; set the options and the personality again). An `error {...}` reply (for example, an illegal move) does not break the client.
- **Reproducibility**: analysis (`analyze_move`, `eval_json`, `bench`) is deterministic: the same sequence of commands in a new process gives the same results. The hash table is not cleared between analyses (reviewing a game is about a quarter faster), so the result of analysing a move may depend on what the engine analysed before it. If you need a result independent of history, send `new_game()` before the analysis. An engine with a style (`set_personality` with other weights) analyses neutrally in a separate table and with separate histories: at the first `analyze_move` or `explain` a second table of size `Hash` is allocated (twice the memory), but the analyses run with a warm table, and the bot's play after an analysis continues with its own, as if there had been no analysis. Bots are reproducible with the same `seed`.
- **Language**: the coach's explanations come in English (the default) and Ukrainian (`language="uk"`, `--lang uk`).

## 11. Common problems

| Symptom | Cause and fix |
|---|---|
| `g++`, `cmake` or `ninja` not found | A new session does not see the user `PATH` yet; add the paths with the command from `CLAUDE.md` §1. |
| `EngineNotFoundError` | The engine is not built or not found: build it (§3.2) or set `REGENCE_ENGINE_PATH`. |
| "Illegal instruction" on another machine | The binary was built with `-march=native`; build with `-DREGENCE_PORTABLE=ON`. |
| `bench guard: ... differs from the expected` | The `Bench:` line in the commit does not match the real `bench`, or the commit has none. Fix the line or pass `--*-bench` explicitly. The value is computed at depth 10. |
| A background match "stopped because the system is running low on memory" | Not enough memory. Close other programs, use `--concurrency 4`. |
| A coach test failed after a search change | The explanation compares search lines, and they changed. Check that the explanation is still right in meaning; if needed, pick a fixture that gives the same motif at several depths. Do not weaken the test. |

## 12. Where things are

```
core/include, core/src   the C++20 engine: evaluation, search, TT, JSON parser and JSON writer; the coach's analyses (`analysis.cpp`) and command
                         parsing (`uci_parse.cpp`); the protocol by command group: `uci_ext.cpp` (loop, `go`),
                         `uci_options.cpp` (`uci`, `setoption`), `uci_position.cpp`, `uci_analysis.cpp`, `uci_bot.cpp`, `uci_tools.cpp`
regence_sdk/             Python SDK: client, schemas, coach, bots, personality presets
tests/                   pytest
tools/                   SPRT, SPRT campaigns (`campaign.py`, `campaigns/*.json`), gauntlet, building commits, GUI games with pondering,
                         the position set and evaluation fitting (`dataset.py`, `tune.py`), the opening book (`book.py`), bot human-likeness (`humanlike.py`),
                         release by tag (`release.py`), coaching quality (`coachbench.py`), mutation testing (`mutate.py`)
fuzz/                    fuzzing targets and the regression corpus
docs/GUIDE.md            this document
ARCHITECTURE.md          the specification
TODO.md                  roadmap and evidence
docs/MEASUREMENTS.md     measurement history from the `sprt-results` branch (generated by `tools.campaign history`)
CLAUDE.md                development rules
.cache/                  (not in git) downloaded tools, built commits, match results
```
