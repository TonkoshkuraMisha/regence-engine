# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow semantic versioning: a change of the protocol or a schema is a major version (minor before 1.0),
a new command, option or tool is a minor version, a fix is a patch.

## [Unreleased]

### Fixed

- Bot mode weakens the engine with default options: `Temperature` (and `bot.temperature` of `set_personality`)
  defaults to 10 cp instead of 0, the SDK's `base_temperature`. With 0, `UCI_LimitStrength` + `UCI_Elo` played the
  best move at every rating (calibration campaign: `TargetElo` 2000, 2400 and 2800 all measured about 2790).
  `Temperature=0` still plays the best candidate.

## [0.2.0] — 2026-12-18

The strength release: the search of 0.1.1 plus milestones M7–M9, and the first parts of M10–M12.

### Strength

- Bench signature **500,127** (0.1.1: 1,221,316). Self-play SPRTs at 8 s + 0.08 s against 0.1.1 and between the
  steps: histories +29.6 Elo, pruning (IIR, improving, futility, SEE pruning) +97.7, correction history +13.4
  (together +155.5 Elo against 0.1.1, 95 %: +129.2 … +183.6), then time management +16.9 and singular extensions
  +39.4. Rating on the CCRL Blitz scale: about **2971** (2937–3006) for the release candidate `811f75a` (gauntlet against Stash 21
  and 25, README); 0.1.1 measured about 2750. Long time control 40 s + 0.4 s: +217 Elo against 0.1.1 (400 games).
- Search: pawn-structure cache, histories (gravity, continuation 1/2, capture, counter-move, history-adjusted LMR),
  IIR, improving flag, futility and SEE pruning, correction history, singular/double/negative extensions with
  multi-cut, time management by best-move stability and score drop, instant play of a forced move.
- UCI option `SearchFeatures` switches single search techniques off (measurements; `bench` always uses all).
- Syzygy endgame tablebases (M12) through Fathom (MIT, pinned): UCI options `SyzygyPath` and `SyzygyProbeLimit`,
  WDL probes in the search, the root ranked by DTZ so a won ending stays won under the 50-move rule, `info tbhits`.
  Self-play with the 3–5-piece tables against none: **+16.3 Elo** (95 %: +5.3 … +27.4, 1,600 games, non-regression
  SPRT H1). Off by default (no tables are shipped), and `bench` never probes, so the signature stays 500,127.
- Lazy SMP (M9): UCI option `Threads` 1–64 (default 1) for `go`; helper threads share only a lock-free
  transposition table. 4 threads against 1: **+180.6 Elo** (95 %: +154.3 … +208.9, 400 games); at `Threads=1`
  no slowdown (non-regression SPRT H1, −0.6 Elo, 20,958 games). `bench`, `analyse`, `analyze_move`, `explain`
  and `eval_json` stay single-threaded and deterministic.
- Texel-tuned evaluation weights passed their SPRT (+109.5 Elo in self-play, 400 games) but are not in this
  release: they come with the next one, together with the tests that pin the old values.

### Coaching

- With Syzygy tables loaded, `analyze_move` reports the tablebase result with best play and after the played move
  (`tablebase`, protocol 1.3; `AnalyzeMoveResult.tablebase`, `None` from older engines or outside the tables), and
  the coach calls a move that throws away a won or drawn ending a blunder and says so first.
- The coach searches at depth 12 by default (`regence-coach`, `coach_game`, `explain_move`; was 10): its verdict
  agrees with a depth-20 reference in 88.8 % of the golden set instead of 77.9 %, for about 3.5 times the time per
  move. `--depth 10` still works. The coaching metrics are now measured at depths 12, 14 and 16.
- Coaching by player level: `CoachInterpreter(player_elo=…)` and `regence-coach --elo N` (also `profile`, `train`).
  Below 1200 one cause in plain words (no "outpost", "mobility", "pawn structure"), below 1800 two, otherwise three;
  the verdict, the tactics and the main cause are the same at every level.
- With a rating the coach also reads the human opening book: in a book position it says how often players of
  that level chose the move and what players rated 2200+ (Lichess) choose most often (`MoveExplanation.typical`).
- `regence-coach`, `profile` and `train` coach the games in parallel (`--jobs N`, default one engine per processor,
  at most 4): the 4 test games at depth 12 in 36 s instead of 94 s. Every game starts from an empty table, so the
  output does not depend on `--jobs` (and no longer on the games before it in the file).
- Sparring: `regence-coach spar --elo N` plays a game against a bot of your level from the start, a FEN, an
  opening (`--opening "e4 c5"`) or an exercise of your training file, then reviews your moves at your level and
  writes the commented game (`regence_sdk.sparring.Sparring` in the SDK).
- An excellent move (within 2 points of expected score of the best) gets no causes: the coach no longer
  nit-picks it ("e4 weakens your king's pawn shield").
- Player profile over many games: `regence-coach profile games.pgn --player NAME` (and `player_profile` in the
  SDK) prints accuracy and errors by game phase and by time per move (Lichess `[%clk]`), the tactics the player
  allows and misses, the evaluation domains of the errors and the three main weaknesses, in English or Ukrainian.
- Training from the player's own mistakes: `regence-coach train games.pgn --player NAME -o training.pgn` writes
  "find the best move" exercises (PGN from the position before each mistake or blunder) with spaced-repetition
  tags in the file; `regence-coach review training.pgn --list` / `<n> right|wrong` drills them.
- `regence-coach fetch <lichess username>` downloads a player's latest games with clocks from the public Lichess
  API (no token, standard library only, one wait and retry on a rate limit).
- Tactical motifs (protocol 1.2, ARCHITECTURE §6.7): `analyze_move` reports the motifs of the best and of the played
  line (`motifs`), and the engine command `motifs [moves …]` those of any line: hanging piece, fork, pin, skewer,
  discovered attack and check, double check, removal of the defender, deflection, attraction, trapped piece, mate,
  back-rank and smothered mate, intermezzo, x-ray, overloaded defender, each with its ply, side, move and squares. SDK: `EngineClient.motifs`, `Motif`,
  `AnalyzeMoveResult.motifs` (`None` from older engines).
- The coach names the tactic: `MoveExplanation.tactics` holds the motif the played move allowed and the one the
  best move had (fork, hanging piece, pin, skewer, discovered attack and check, double check, overloaded
  defender, deflection, attraction, trapped piece, intermezzo, x-ray, back-rank and smothered
  mate), with the move, squares, pieces and a sentence in English or Ukrainian; that sentence is the
  second sentence of the summary when no mate is involved. `tools.motifbench` measures the motifs against the
  Lichess puzzle themes.
- `analyze_move` reports the threat (`threat`): the opponent's best move if the mover could pass, with its gain
  and motifs; the coach says "the move ignores the threat Nc7+ (a fork)" when the played move lets the opponent
  carry it out at once.
- Coaching in English, now the default, and Ukrainian (`CoachInterpreter(language="uk")`, `regence-coach --lang uk`).
  **Breaking:** the Russian texts are gone (`language="ru"` is rejected), and `MoveClassification.label_ru` is
  removed: use `classification.value` or `CLASSIFICATION_EN` / `CLASSIFICATION_UK` from `regence_sdk.coach_texts`.
  The bot presets have English display names and descriptions.
- Game coaching from PGN: `regence-coach` command line, `parse_pgn`, `coach_game`, `write_pgn`, game report with
  accuracy, ACPL and key moments; engine command `replay`.
- `parse_pgn` keeps castling written with zeros (`0-0`, `0-0-0`): the move-number rule no longer strips their
  first digit (found by a property test).
- Consecutive analyses keep the transposition table: coaching a game is about a quarter faster. An analysis can now
  depend on the earlier commands of the process; `new_game()` gives the history-independent result. An engine with
  a style analyses in a second table of `Hash` size with its own histories (memory doubles once it analyses), so its
  analyses are warm too and its play after an analysis continues as if there had been none.
- Coaching quality is measured: `tools.coachbench` on a golden set of 507 judged moves (Lichess puzzles and rated
  games, CC0) reports stability, faithfulness and agreement with a depth-20 reference; CI fails on a drop.

### Bots

- Human opening book per rating band (2 million Lichess games, CC0, 3.8 MB) shipped with the SDK and used by default;
  engine option `BookFile` and command `book`.
- One portable sampler (SplitMix64) in the engine and the SDK: the same seed gives the same move on every platform
  and compiler. **The same seed gives other moves than in 0.1.1.** Diagnostic command `bot_sample`.
- Bot levels (`TargetElo`, `UCI_Elo`, `club_1400`) are **not calibrated** and play stronger than in 0.1.1, because the
  engine behind them is stronger. Calibration is milestone M11.

### SDK

- `EnginePool`: several engine processes for concurrent work, health check before lending, restart of a hung or
  crashed engine, `EnginePoolFull` when too many callers wait.
- Request ids (protocol 1.1): `id <n> <command>` makes every JSON reply of that command start with `"id":n`;
  `protocol` reports `"minor":1`. The SDK numbers its JSON requests with such engines and kills the engine when a
  reply carries another id (a pipe out of step). Engines and clients that do not use ids are unaffected.
- Platform wheels with the engine inside (`win_amd64`, `manylinux_2_28_x86_64`, `tools.wheel`): `pip install` and
  `regence-coach` work with no setup; `REGENCE_ENGINE_PATH` still overrides the bundled engine.
- Engine command `protocol` (`protocol {"version":1}`); `EngineClient.start()` refuses an engine with another
  protocol major version or without the command, naming both versions.
- A read that does not complete (timeout, cancellation, engine exit) kills the engine and poisons the client, so a late
  answer is never read as the reply to the next command; `EngineClient.restart()`.
- `tools.match` (SPRT, gauntlet), `tools.campaign` (unattended campaigns on another machine), `tools.dataset`,
  `tools.tune` (Texel tuner, tunable evaluation parameters `eval_params`/`eval_coeffs`), `tools.book`,
  `tools.humanlike`.
- Releases are published by CI from a tag `v*` after every job passed (`tools.release`): engine archives for Windows
  and Linux, wheel, sdist, `SHA256SUMS.txt`, notes from this file; `vX.Y.Z-rc.N` tags make pre-releases.

### Repository

- `tools.campaign verdict` (a job's result as a PR comment, `--post` with `gh`) and `tools.campaign history`
  (`docs/MEASUREMENTS.md`, generated from the results branch).
- `tools.campaign status` reports a job as done only once the runner finished it; a bound crossed inside a chunk
  still being played shows as provisional (`H1?`).
- Core code layout: the protocol handlers are split by command group, the coaching analyses are plain C++
  functions returning structs, all JSON replies go through one typed writer (byte-identical output); C++ unit tests
  (`regence_unit`, doctest) run in every pytest job.
- `.clang-format` (core, fuzz and C++ tests formatted once, bench unchanged), pre-commit hooks (ruff, clang-format,
  whitespace, LF) run by CI (ruff runs from `uv.lock`, so a Dependabot bump stays green), Dependabot for Actions and
  `uv.lock`, `CONTRIBUTING.md`, `SECURITY.md`.

### Robustness

- Standard UCI compliance (`fastchess --compliance` 40/40, 500 GUI-style games with pondering), Chess960, input
  hardening; fuzzing of the command handler, the JSON parser and the book reader; ASan/UBSan and clang-tidy in CI.
- Evaluation parameters belong to an evaluator instance (several engines in one process); first C++ self-test
  (`regence_selftest`).

## [0.1.1] — 2026-11-18

- One version in `pyproject.toml`, `regence_sdk.__version__` and the engine's `id name`, checked by a test.

## [0.1.0] — 2026-11-18

- First release: explainable HCE with `EvalTrace` (8 domains), PVS search, coaching (`analyze_move`), personalities
  and the Boltzmann bot model, async Python SDK.
