# TODO.md — Roadmap and Quality Checklists

Rules (see `CLAUDE.md` §5): write tests first, implement completely, pass **all** gates
(`cmake --build build`, `ruff check`, `ruff format --check`, `mypy regence_sdk tests tools`, `pytest -v`),
and only then tick `[x]` with verification evidence.

---

## Milestone 0 — Project governance, toolchain and CI foundation ✅

- [x] `CLAUDE.md`: agent constitution, exact Windows commands, C++/Python standards, TDD loop — *written*
- [x] `ARCHITECTURE.md`: topology, EvalTrace maths, search spec, softmax model, wire protocol, verification matrix — *written*
- [x] `TODO.md`: 6 milestones with atomic tasks and DoD — *this file*
- [x] `.gitignore` (build/, cmake-build-*/, .venv/, caches, .idea/, *.exe/*.o/*.obj); `.idea/` removed from the git index (files kept on disk)
- [x] `.editorconfig`: UTF-8, LF, 4 spaces for Python/C++, 2 for JSON/YAML/TOML
- [x] `pyproject.toml`: package `regence_sdk` (uv_build, `module-root = ""`); `pydantic` via `uv add`; dev `pytest`, `pytest-asyncio`, `ruff`, `mypy` via `uv add --dev`; `[tool.ruff]`, `[tool.mypy] strict = true` (+ pydantic plugin), `[tool.pytest.ini_options] asyncio_mode = "auto"`
- [x] `CMakeLists.txt`: C++20, FetchContent `Disservin/chess-library` pinned @ `f18bea6`, unified `${CMAKE_BINARY_DIR}/bin`, `-Wall -Wextra -Wpedantic`, Release `-O3 -march=native -funroll-loops` via generator expressions, MSVC branch, `-static` on MinGW
- [x] `.github/workflows/ci.yml`: Windows (MSYS2 UCRT64 GCC + Ninja) and Linux (GCC) jobs; build → ruff → ruff format → mypy → pytest — *first executed on GitHub in M6 (run 44319190191)*
- [x] `core/src/main.cpp` with `std::cout << std::unitbuf`, linking chess.hpp; `regence_sdk/__init__.py`; `tests/conftest.py`; `tests/test_smoke.py`
- [x] Removed the `uv init` placeholder package `src/regence_engine/` and its `[project.scripts]` entry

**DoD (verified 2026-11-18):**
- Clean configure + build with Ninja/g++ 16.2.0: **0 warnings** under `-Wpedantic`; binary at `build/bin/regence_engine.exe`.
- `objdump -p`: imports only `KERNEL32.dll` + `api-ms-win-crt-*` (static libstdc++/libwinpthread confirmed).
- `uv run ruff check .` → *All checks passed*; `uv run ruff format --check .` → 10 files already formatted.
- `uv run mypy regence_sdk tests` → *Success: no issues found in 6 source files*.
- `uv run pytest -v` → **4 passed** in 0.09 s (import/version, unified bin path, raw-pipe UCI handshake, async client handshake).

---

## Milestone 1 — C++20 core skeleton, MoveGen (`chess-library`) and UCI base ✅

- [x] chess.hpp integration (FetchContent pinned @ `f18bea6`, SYSTEM include) — 26 perft reference counts match
- [x] `perft <d>` / `divide <d>` / `go perft <d>` with single-line JSON replies — depth 0..12 validated, bad depth → `error`
- [x] UCI loop: `uci` (id + options + `uciok`), `isready` (answered during search), `ucinewgame`, `position startpos|fen … moves …` with legality checks and `error {json}` (board left unchanged on failure), `go` (depth/movetime/nodes/clock/infinite/searchmoves/ponder/mate), `stop`, `quit`, EOF handling (finite search finishes, infinite aborts), unknown commands → `info string`, CRLF/blank lines tolerated
- [x] Single mutex-guarded `emit()`; every line `\n` + flush (plus `std::unitbuf`)
- [x] `.gitattributes` pinning LF (`* text=auto eol=lf`), since this machine has `core.autocrlf=true`
- [x] `tests/test_engine_uci.py` (61 tests):
  - [x] perft startpos d1–5 = 20 / 400 / 8,902 / 197,281 / 4,865,609
  - [x] Kiwipete d1–4 = 48 / 2,039 / 97,862 / 4,085,603; standard positions 3 (EP, d1–5), 4 (d1–4), 5 (promotions, d1–4), 6 (d1–4)
  - [x] divide sums/lists every root move; capture-promotions distinct; `go perft` alias
  - [x] handshake + option parsing; unknown/invalid `setoption` → `EngineCommandError`; `ucinewgame`
  - [x] position with moves, en passant, castling, under-promotion; illegal move and 3 invalid FENs rejected with pipe kept in sync
  - [x] `go depth` (legal move, info depths 1..N, PV/ponder consistency), `nodes`, `movetime 500` within 350–650 ms, clock budget, `searchmoves`, checkmated root → `bestmove 0000`
  - [x] `go infinite` + `stop` (< 0.5 s), `isready` during search, bestmove held until `stop` even at the depth cap (bare kings)
  - [x] EOF/quit lifecycle, 20× immediate-flush round trips, client context-manager shutdown

**DoD (verified 2026-11-18):**
- `perft 5` from startpos = **4,865,609** nodes in **15 ms** (engine-reported `time_ms`; target < 100 ms; ≈ 324 M leaf nodes/s with bulk counting).
- `uv run pytest -v` → **65 passed** in 4.7 s (61 in `test_engine_uci.py` + 4 smoke); UCI suite re-run 3× with no flakes.
- Mutation check of the new suite: removing the legality check → caught; holding no `bestmove` until `stop` → caught (after adding the bare-kings case); removing the explicit flush → survives by design (`std::unitbuf` still flushes).
- Build 0 warnings (`-Wpedantic`); `ruff check` / `ruff format --check` clean; `mypy --strict` clean (7 files).
- Note: the tests were written after the prior-art implementation, so apart from two cases with wrong test data, they passed on first run. The mutation check above stands in for the missing red phase.

---

## Milestone 2 — Explainable HCE evaluator (`EvalTrace`) and symmetry verification ✅

- [x] `eval_trace.hpp`: 8 domains × 2 colours × (mg, eg), 23 features, `taper`, `scale_pct`, exact `to_json`
- [x] Rename JSON term key `space` → `space_and_outposts` (C++ `TERM_NAMES`, `schemas.TERM_NAMES`/`TERM_OPTION_NAMES`, coach; option `W_Space` and feature `space` unchanged)
- [x] `personality.hpp`: weight vector, caution (`ks_own`) / aggression (`ks_enemy`), contempt, bot parameters
- [x] `evaluator.cpp`: material, PSQT, pawn structure, mobility, king safety, threats, space/outposts, tempo; tapered; personality-weighted; colour-symmetric
- [x] `eval_json [weighted]` command (`trace` kept as an alias with its own reply keyword; unknown args → `error`)
- [x] `EngineClient.eval_json(fen, moves, weighted=False)` (replaces `trace()`), validated with `extra="forbid"`
- [x] `regence_sdk/fen.py`: `mirror_fen()` (ranks, colours, stm, castling incl. ordering, EP rank 3↔6, 4- or 6-field FEN, strict validation)
- [x] `tests/test_eval_trace.py` (160 tests):
  - [x] mirror utility: 6 worked examples, involution on 20 FENs, 5 malformed inputs rejected
  - [x] mirror symmetry of `total`, `total_stm`, `phase`, every `terms[d].cp`, raw per-colour mg/eg and all 23 features across **50 FENs** (16 curated + 34 seeded random walks, phases 0–24)
  - [x] `total == Σ cp` **and** each `cp == taper(white − black)` for all 50
  - [x] feature detection: doubled, isolated, backward, passed (free/blocked/guarded/advanced), connected (phalanx/chain) pawns; bishop pair + exact bonus; hanging (loose vs defended), pawn threat, minor-on-rook; outpost (valid/contestable/unsupported); rook open/semi-open/7th; central space; king shield, open king files, king attackers/units
  - [x] material/phase sanity: extra queen = +900…+1100 at phase 20; startpos = tempo only (18 cp); phase 0/4/8/20/24 and clamping
  - [x] personality: neutral weighted == objective (10 FENs); weighted `cp` matches the §3.3/§5.1 formula exactly for 3 weight profiles × 5 FENs (both engine colours); doubling W_Mobility doubles mobility cp (±1) and leaves the other terms unchanged

**DoD (verified 2026-11-18):**
- **100% mirror symmetry on 50 FENs** (per term, per colour, per feature); all feature-detection tests pass.
- `uv run pytest -v` → **225 passed** in 10.0 s (160 eval + 61 UCI + 4 smoke).
- Mutation check (5 injected bugs, all caught): black PSQT file-flip → 51 failures; `total ≠ Σ cp` → 104; aggression/caution swapped in threats → 2; outposts ignoring enemy pawns → 1; king zone shifted the wrong way for black → 32.
- Build 0 warnings; ruff + ruff format clean (13 files); mypy strict clean (9 files).
- Note: again the implementation predated the tests, so the red phase was only collection (`regence_sdk.fen` and `eval_json` missing). The mutation check substitutes for it.

---

## Milestone 3 — High-performance search (PVS, TT, QSearch+SEE, MultiPV) ✅

- [x] `tt.hpp`: 64-bit keys, mulhi indexing (MSVC `__umulh` branch), depth-preferred + generation ageing, mate-score ply adjustment — TT reuse test: repeated depth-9 search uses < 50% of the nodes
- [x] SEE (swap list, x-rays, king-recapture legality) + `see <uci>` command + 11 hand-computed cases. **Bug fixed:** the early-exit branch kept the speculative gain of the declined capture (the CPW example gave −70 instead of −220)
- [x] Move ordering TT → good captures (MVV-LVA/SEE) → promotions → killers → history → bad captures
- [x] PVS + check extension + RFP + NMP + LMP + LMR + mate-distance pruning
- [x] Aspiration windows (±25 cp from depth 5, δ×2 per fail, full window after 3 fails) on MultiPV line 1; root beta cutoff; re-search count reported via `info string search nodes … aspiration_researches k`
- [x] Quiescence with stand-pat, SEE pruning, delta pruning, PV collection to quiet leaves
- [x] Time management (movetime hard deadline; clock soft/hard budget) — covered by the M1 timing tests
- [x] Board-history capacity reserved at search start (make/unmake `MAX_PLY + 8` null moves); hot-loop allocation audit made measurable via `allocs` (replaced global `operator new`, `core/src/diagnostics.cpp`)
- [x] MultiPV root exclusion with sorted, distinct lines and full legal PVs; clamped to the number of legal moves
- [x] Leaf `EvalTrace` extraction along each PV (leaf FEN == position after the PV; static trace == position after the move)
- [x] `tests/test_search.py` (36 tests): SEE ×12, mates ×11 + mated-in-1 + aspiration jump + stalemate/checkmate roots, WAC legality + pass rate, MultiPV ×3, leaf traces, quiescence, TT reuse, allocation discipline, 300-ply history

**DoD (verified 2026-11-18):**
- **Mates:** 11/11 solved (6 × mate-in-1, 3 × mate-in-2, 2 × mate-in-3, both colours). Mate-in-1/2 values are exact. Every PV is replayed through move generation and ends in checkmate. Mated-in-1 is reported as `mate -1`.
- **WAC subset:** **23/24 = 96 %** at 1 s/position (target ≥ 80 %). The only miss is WAC.002 (…Rxb2, a deep pawn-endgame combination).
- **MultiPV:** K=5 lines distinct, sorted, with legal PVs at the requested depth.
- **Allocation discipline:** 275 heap allocations for a 482k-node 10-ply search, ≈ 28 per iteration and < 0.001 per node.
- **Mutation check (3/3 caught by the intended test):** reverting the SEE fix → `test_see[cpw-minus-220]`; disabling the aspiration re-search → `test_mate_score_survives_aspiration_jump`; a `std::vector` in `negamax` → `test_hot_loop_does_not_allocate`.
- `uv run pytest` → **261 passed** (36 search + 160 eval + 61 UCI + 4 smoke), about 45 s in total. Build 0 warnings; ruff and mypy strict clean.
- **Benchmark:** search is deterministic. The signature is `position startpos moves e2e4 e7e5 g1f3 b8c6 f1b5` + `go depth 12` = **841,297 nodes**. On this laptop (i5-11400H), throughput varies about 2× between identical runs from turbo/power states: **0.9–1.7 M nps** (6 runs, 498–939 ms). Earlier single readings (1.9M, 0.74M) fall inside this noise band, so there is no regression. Use node counts, not nps, for comparisons on this machine.
- **Observation (not tuned):** in the benchmark position, aspiration costs about 26 % more nodes to depth 12 than a full window (841k vs 669k). Tuning δ or disabling it needs game-play testing (M6 `bench`/SPRT), not single-position node counts.

## Milestone 4 — Coaching and personality UCI extensions (`analyze_move`, `set_personality`) ✅

- [x] `analyze_move move <uci> [depth|multipv|movetime]`: MultiPV root, forced-move refutation search, quiet leaf traces (`Searcher::quiescence_line`), `best_leaf_trace`, `played_leaf_trace`, `delta_trace` (mover POV), `complexity`, `candidates`, `nodes`/`time_ms`; neutral personality, restored afterwards. `explain` kept as the legacy command.
- [x] Complexity formula aligned with ARCHITECTURE §5.2 (κ king-attack term, weights 0.25/0.20/0.15/0.10/0.25/0.05); `king_attack_units` added to the `complexity` object of `analysis` and `analyze_move`
- [x] `set_personality json <compact_json>`: partial updates, strict key/type/range validation, atomic (an error changes nothing), `personality {json}` full echo, TT and history cleared before the next search (hot-swap), reseed on a changed seed. Shares state with `setoption` (`ks_own` = Caution, `ks_enemy` = Aggression, `weights.king_safety` = W_KingSafety).
- [x] JSON parser `core/include/json.hpp` + `core/src/json.cpp` (written from scratch, MIT, no dependencies): objects, arrays, strings with `\uXXXX`/surrogate pairs → UTF-8, numbers (integer vs fractional, int64 overflow flag), literals, duplicate-key rejection, nesting limit 32, byte-offset error messages
- [x] `schemas.py`: `AnalyzeMoveResult`, `DeltaTrace`, `PersonalityEcho`, `BotSettings`; `Complexity.king_attack_units` (all frozen, `extra="forbid"`)
- [x] `EngineClient.analyze_move()` / `set_personality()` (mapping, `PersonalityEcho` or raw JSON text; `{}` reads the current personality)
- [x] `tests/test_uci_extensions.py` (80 tests): schema round trip and invariants on 14 positions; exact `delta_trace` (both colours); blunder, missed mate, best move, single legal move, movetime, 9 bad-input cases, mated root; neutral-and-restored personality (identical to a fresh neutral engine); reply latency; complexity formula and κ; `set_personality` echo, merges, spec example, `setoption` sharing, unicode escapes, 32 invalid documents (atomicity checked after each), offset in parser errors, `json` keyword required, weighted eval, hot-swap bestmove, TT invalidation

**DoD (verified 2026-11-18):**
- **Schema validation:** every `analyze_move` and `personality` reply validates against the Pydantic models (`extra="forbid"`) and survives a `model_dump_json` → `model_validate_json` round trip on 14 positions (both colours, castling, en passant, promotions, checks, mates, a single legal move).
- **`delta_trace` exactness:** `terms[d] == σ·(played_leaf.cp[d] − best_leaf.cp[d])` and `total == Σ terms == σ·(played_leaf.total − best_leaf.total)` on every case. Qxd5?? exd5 gives `delta_cp` ≥ 600, with material as the largest loss.
- **Hot-swap:** Greek-gift position (`r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 8`, depth 8): neutral plays **Ng5**; after `set_personality` with a Tal profile (material 60, threats 150, mobility 140, ks_own 60, ks_enemy 250) it plays **Bxh7+**, and after swapping back it plays Ng5 again. A swapped search is node-for-node identical to a fresh process with the same personality, which proves the TT is invalidated.
- **Latency (no buffering):** the reply arrives within 50 ms of the engine's reported search time (test asserts < 50 ms). Measured over 10 runs (movetime 100–500 ms, MultiPV 3, ~6.5 KB line): mean 3.5 ms, max 27 ms.
- **Mutation check (4/5 caught):** σ fixed to +1 → `test_analyze_move_black_mover_sign`; non-atomic `set_personality` → `test_set_personality_partially_valid_object_changes_nothing`; κ weight 0 → both complexity tests; hot-swap without TT invalidation → `test_hot_swap_invalidates_transposition_table`. **Survivor:** removing the quiescence extension of the leaves. Over 2,936 leaves (64 positions × 6 moves × depths 1/2/3/5, best and played lines) the extension added **0** moves, because exact search PVs already carry the qsearch line to a quiet position. It is kept as the spec's guarantee for truncated PVs (mate-distance pruning, draw cut-offs), but no reachable test input exercises it.
- `uv run pytest` → **341 passed** (80 M4 + 36 search + 160 eval + 61 UCI + 4 smoke) in about 25 s. Build 0 warnings; ruff, ruff format and mypy strict clean.

---

## Milestone 5 — Python async SDK, coach interpreter and stylized bot selector ✅

- [x] `schemas.py` final models: `MoveExplanation` (now `played_*` fields, built from `analyze_move`), `MoveClassification.label_ru`, `BotProfile` (name pattern, `to_personality()` → `set_personality` document), `BotDecision`, `CandidateProbability`, `TimeModel`
- [x] `engine_client.py` final API: `apply_profile`/`reset_profile` now use `set_personality` (`NEUTRAL_PERSONALITY`), in addition to the M1–M4 API (lock, timeouts, deferred-error sync, `go_infinite`/`stop`, kill fallback)
- [x] `coach_interpreter.py` rewritten for `analyze_move`: ARCHITECTURE §7 bands, mate overrides and the 200 cp floor (`classify_move`), motif from `delta_trace` share, up to 3 root causes ranked by loss, explanations **in Russian** from quiet-leaf feature differences, Russian summary. Material is described by the **net** per-piece balance (trades cancel), separating "you lose" from "you miss a win" by comparing with the root.
- [x] `bot_selector.py`: `elo_temperature_factor`, `effective_temperature`, `blunder_cap`, `boltzmann_probabilities`, `think_time` (§5.4), `BotSelector.decide/choose_move` with the reproducible draw order of §5.5
- [x] Presets in `regence_sdk/personalities/`: `tal_attacker`, `petrosian_iron`, `capablanca_clarity`, `kasparov_dynamic`, `club_1400` (Russian display names and descriptions) + `load_profile()` / `available_profiles()`. Bundled in the wheel (checked with `uv build --wheel`).
- [x] `tests/test_coach_explanations.py` (32 tests): win-probability model, Russian plurals and formatting, all classification bands and overrides; on real FENs: hanging queen (3…Qe4+?? in the Scandinavian), missed mate (4.d3?? with Qxf7# on), missed mate while winning (back rank), best move (mate and quiet), positional mistakes (8.b4?! pawn structure, 8.h4?! king shelter), root-cause ranking. Every summary and insight is checked to contain no Latin letters outside move notation.
- [x] `tests/test_bot_personalities.py` (47 tests): softmax maths (sums to 1, exact Boltzmann ratios, T ≤ 0.5 ⇒ argmax, T → 0 convergence, cap masking, invalid input), temperature monotone in Elo and complexity, cap formula, time model (formula, opening factor, clamps, log-normal σ), presets, `set_personality` round trip, seeded determinism, sampling frequencies within 4σ over 4,000 draws, Tal vs Petrosian

**DoD (verified 2026-11-18):**
- **Russian coaching:** e.g. `Qe4+ — грубая ошибка: на 9,6 пешки слабее, чем Qd6. После Qe4+ и форсированного продолжения вы теряете ферзя; ход Qd6 этого избегает.`; `d3 — грубая ошибка. Вы упустили форсированный мат в 1 ход: Qxf7#.`; `h4 ослабляет пешечное прикрытие вашего короля.`; `Qxf7# — лучший ход: он ведёт к мату в 1 ход.`
- **Tal ≠ Petrosian (seeded, 34 positions × 2 samples):** aggression is measured as pressure on the opponent (§8: king attack units + 10 × attacked/hanging enemy pieces + 40 × check). Tal's mean is higher **and** Tal is ahead in more positions than behind. Out of sample (12 held-out positions not used for any decision): Tal 7.46 vs Petrosian 3.58, ahead in 8 positions, behind in 1, and still ahead by 3.2 after removing his best position. On the 22 development positions the effect is weaker (ahead in 7, behind in 3).
- **History of the metric (recorded honestly):** the first metric (king attack units + check + capture) passed, but only because of one position (Bxh7+). Without it, Petrosian scored higher, partly because the capture bonus rewarded his pawn grab Qxb7. It was replaced by the pressure metric (captures excluded) and checked on held-out positions. A stronger-contrast variant of the presets did not help, so the presets were left as they were.
- **Mutation check (8/8 caught):** "good" band ending at 5 (old draft); root causes ranked best-first; English left in a summary; motif ignoring tactics; blunder cap ignored; temperature ignoring complexity; sampling always taking the best move; Tal given Petrosian's style (the statistical test fails).
- **Lint configuration change:** RUF001 flags Cyrillic letters that look Latin, which conflicts with the Russian-text requirement. `allowed-confusables` in `pyproject.toml` whitelists only those 24 Cyrillic letters; the rule stays active for every other confusable.
- `uv run pytest` → **420 passed** (32 coach + 47 bots + 80 M4 + 36 search + 160 eval + 61 UCI + 4 smoke) in about 37 s. Build 0 warnings; ruff, ruff format and mypy strict clean.

---

## Milestone 6 — E2E benchmarks, stress testing and release packaging ✅

- [x] Concurrent async stress test: 8 `EngineClient` processes × 50 mixed commands (search, infinite + stop, MultiPV, `analyze_move`, `eval_json`, perft, SEE, `set_personality`, `ucinewgame`), plus 8 tasks × 25 commands sharing **one** client (exercises the `asyncio.Lock`): no deadlocks, no timeouts, every reply validated
- [x] Long-running soak: **10,000 searches** of mixed commands on one engine (Hash 1 MB so the table is fully touched during warm-up), RSS sampled every 500 searches with `psutil`: worst sample after warm-up **+0.19 %** over the warm-up baseline (22.64 → 22.69 MiB; limit +5 %)
- [x] `bench [depth N]` command (ARCHITECTURE §6.2): 8 fixed positions, neutral personality, fresh 16 MB hash per position, so the result is independent of earlier commands and of `Hash`; an interrupted bench answers `error` instead of a partial signature; `EngineClient.bench()` + `BenchResult`
- [x] `README.md`: build, SDK install, quick starts for the coach and a bot (both executed, real output pasted), protocol summary, development commands, licences; `LICENSE` (MIT) and `THIRD_PARTY_NOTICES.md` (chess-library MIT notice, GCC runtime exception)
- [x] `uv build` wheel + sdist with `License-Expression: MIT` and both licence files; the wheel was installed into a fresh isolated venv and used (presets load, engine found through `REGENCE_ENGINE_PATH`)
- [x] CI green on GitHub for Windows + Linux: run 44319190191 (commit 8f3e416), both jobs green, **432 passed** on each. The Linux bench signature is **1,221,316 nodes** with identical per-position counts, the same as on Windows: search and evaluation are deterministic across OS and compiler. The first run (44317910244) failed on Linux: the local `quoted()` helper clashed with `std::quoted` via argument-dependent lookup (`<iomanip>` is reachable transitively in libstdc++ on Linux). It was reproduced locally with `-include iomanip` and fixed by renaming it to `json_string()`.

**DoD status (verified 2026-11-18, except CI):**
- **Bench signature:** `bench` (depth 10) = **1,221,316 nodes**, per position `[194110, 482337, 44557, 71238, 114330, 68219, 203323, 43202]`, identical across runs, processes, `Hash` sizes and prior personalities. Throughput on this laptop: 1.18–1.73 M nps (705–1034 ms) over 4 runs; compare node counts, not nps.
- **Stress:** 8 × 50 commands across processes and 8 × 25 on a shared client, both pass. Removing the client lock (mutation) makes the shared-client test fail immediately.
- **Soak:** 10,000 searches, RSS +0.19 % after warm-up; the engine made 1,245,050 heap allocations in total (≈ 125 per command, all outside the search hot loop; see M3).
- **Bug found and fixed:** `bench` followed by `quit` reported a truncated count (911 nodes) as if it were the signature. Now covered by `test_interrupted_bench_reports_an_error_not_a_signature[stop|quit]`, which failed before the fix.
- `uv run pytest` → **432 passed** (12 stress/bench + 420 earlier) in about 53 s. Clean rebuild 0 warnings; static linking verified (only `KERNEL32.dll` and `api-ms-win-crt-*`); ruff, ruff format and mypy strict clean.

**DoD:** stress and soak tests pass; README complete; CI green on both platforms.

---

## Milestone 7 — Strength measurement and SPRT testing infrastructure ✅

Nothing below M7 can be judged without it: until now, search changes were compared by node counts, which say nothing about playing strength.

- [x] Game-play harness: pinned `fastchess` v1.8.3-alpha (MIT; SHA-256 per platform in `tools/pins.py`), CC0 books `UHO_Lichess_4852_v1.epd` (SPRT) and `noob_3moves.epd` (gauntlet) pinned by commit + SHA-256, `uv run python -m tools.match sprt|gauntlet|verify`. Statistics are recomputed from the PGN by `tools/sprt.py` (pentanomial, logistic Elo with 95 % interval, normal-approximation LLR, gauntlet fit), independently of fastchess; games are paired by their `[FEN]` tag. The runner puts itself into a kill-on-close job (Windows) / parent-death signal (Linux), so fastchess and its engines cannot outlive it
- [x] SPRT protocol documented in `ARCHITECTURE.md` §9: STC 8+0.08 (`Hash=16`) and LTC 40+0.4 (`Hash=64`), gainers `[0, 5]`, non-regressions `[-5, 0]`, logistic Elo, α = β = 0.05, one thread, fishtest adjudication; CLAUDE.md §5 requires an SPRT result for every change to search or evaluation
- [x] Reproducible build pairs: `tools/build.py <ref>` checks the ref out into its own worktree under `.cache/`, builds it with `REGENCE_PORTABLE=ON` and caches `regence-<sha12>`; both sides of every match come from it
- [x] Absolute strength anchor: gauntlet against 3+ engines with published CCRL Blitz ratings that bracket Regence; report the estimated CCRL-scale rating with its error bar in `README.md` → **about 2750 CCRL Blitz (95 %: 2728–2779)** for `dfdb5ec`. Anchors Stash 14/17/19/21/25 (2058/2296/2472/2713/2932, GPL-3, built from pinned commits, used only as opponents), 200 pairs each at 10+0.1, `noob_3moves.epd`, concurrency 5, 2,000 games in 2 h 32 min, 0 crashes. Scores 97.0 / 91.6 / 80.9 / 61.8 / 24.6 %; fit 2753.6, σ_stat 9.4, σ_anchor 8.8; Stash 14 and 17 flagged (outside [0.1, 0.9]). Two games lost on time, one by each side (Regence: game 1786, 103 ms overrun at 0.1 s increment under concurrency 5); the `Move Overhead` option of M8 exists for exactly this. Caveats (shorter TC than CCRL, correlated anchor errors) are stated in `README.md`
- [x] Bench stays the functional signature: the expected value is the last `Bench: <n>` line of the commit message (or `--expect-bench`); a missing or different value aborts with exit code 2 (checked: HEAD without a Bench line → refused; `--expect-bench 1221317` → refused; 1221316 → built)
- [x] Settle the open M3 question: SPRT aspiration windows on vs off → **aspiration windows stay**. `dev` = local branch `exp/no-aspiration` (`aa85ed4`: `ASPIRATION_MIN_DEPTH = MAX_DEPTH + 1`, Bench 1,222,016) vs `base` = `dfdb5ec` (Bench 1,221,316), STC, non-regression bounds `[-5, 0]`: **H0 accepted** after 2,580 games (2 h 59 min, concurrency 5): +775 −910 =895, pentanomial `[125, 333, 475, 266, 91]`, **−18.2 Elo (95 %: −28.3 … −8.1)**, LLR −2.95 (fastchess) / −2.98 (`tools/sprt.py`), verdicts agree. The 26 % extra nodes on one position were not a loss: without the windows the engine is about 18 Elo weaker

**DoD:** a documented one-command match runner; at least one SPRT completed end to end (aspiration windows); an absolute rating estimate with error bars published in `README.md`.

---

## Milestone 8 — Standard UCI compliance, GUI compatibility and hardening ✅

- [x] Pondering: `option name Ponder type check`; `go ponder` searches with no time limit and holds `bestmove`; `ponderhit` starts the clock budget of that `go` at the moment of ponderhit (searcher start time is atomic and reset from the protocol thread); `stop` and EOF end a ponder search at once; a ponder search that already finished answers immediately on ponderhit; `ponderhit` while idle → `info string`
- [x] Standard strength-limit options `UCI_LimitStrength` + `UCI_Elo`, the same state as `BotMode`/`TargetElo`
- [x] `Move Overhead` (spin 0–5000, default 10; subtracted from `movetime` and clock budgets) and `Threads` (spin 1–1; other values → `info string … using 1`)
- [x] `UCI_Chess960`: Shredder/X-FEN castling letters, king-takes-rook castling in and out (`move_str()` for every protocol move), standard mode rejects non-`KQkq` castling fields
- [x] GUI smoke tests: scripted games with pondering on and off, increment and `movestogo` clocks, zero time losses over 500 games. fastchess cannot ponder, so `tools/gui_games.py` acts as the GUI: it charges each clock with wall time from `go`/`ponderhit` to `bestmove`, sends `go ponder` after every `bestmove … ponder …`, answers with `ponderhit` or `stop` + `go`, and checks every move against a referee engine. Run on 2026-11-19: 500 games (`--ponder mixed`, concurrency 4, `noob_3moves.epd`, `Hash=16`, `Move Overhead=30`), controls 2 s+20 ms, 3 s/20 moves, 1 s+50 ms, 4 s/40 moves: 69,061 moves, 22,792 ponderhits and 10,756 ponder misses, **0 time losses, 0 illegal moves, 0 failures**, lowest clock left 34 ms, 24.7 min
- [x] CI hardening: Linux job built with `-fsanitize=address,undefined` running the full pytest suite; `clang-tidy` with a checked-in config, warning-free. `.clang-tidy` pins clang-tidy 23.1.4 (warnings are errors, header filter matches both path separators so Windows runs check `core/include` too); CI jobs `sanitizers` (RelWithDebInfo ASan+UBSan engine, pytest `-m "not slow and not timing"`, sanitizer logs to files) and `clang-tidy` (`core/src`, `fuzz/`); the 11 wall-clock tests carry the `timing` marker. **CI run 44455987954 (`a7fda7c`, 2026-11-19): sanitizers 568 passed, 16 deselected, no sanitizer report; clang-tidy clean.** The first run (`7b7be54`) found 4 header findings missed locally (path separator), a Linux-only mypy error in `tools/gui_games.py` and a build-dir mismatch with `test_smoke.py`; fixed in `e36a277`
- [x] Fuzzing: libFuzzer targets for the JSON parser and the command line handler, run in CI for a fixed time budget; corpus checked in. `fuzz/fuzz_json.cpp`, `fuzz/fuzz_uci.cpp`, `fuzz/standalone_main.cpp` (seeded mutator, crash handler, hang watchdog) for MinGW, `fuzz/corpus/` with the `regression_*` inputs (one per crash or hang). **CI run 44455987954: libFuzzer + ASan/UBSan, JSON 8,022,687 runs in 121 s, command handler 6,952 runs in 241 s, no finding**
- [x] Documentation cleanup: dropped the outdated "pre-existing code" note at the top of this file, the "not yet executed on GitHub" remark in M0, and the "predates this spec" sentence in `ARCHITECTURE.md` §6.6

**Bugs found by fuzzing and the assertion builds (each fixed, each with a test and a corpus input):**
1. `go foo depth 2` searched forever: an unknown word consumed the next one as its value. Numeric keywords now require an integer (`error` otherwise); unknown words are skipped alone.
2. `position startpos moves weighted`: chess-library's square parser turned `we` into an out-of-range square → out-of-bounds read. Move text is checked against `[a-h][1-8][a-h][1-8][qrbn]?` first.
3. Chess960 FEN with a stray byte in the castling field → castling right on an invalid file → out-of-bounds table read in move generation. Castling field charset checked; every right needs its king on the back rank and an own rook on its file.
4. Standard FEN `r3k2r/8/8/8/8/8/8/R4K1R w KQkq` generated a castling move printed `f1g1` next to the ordinary `f1g1`. Standard chess now requires king on e1/e8 and rooks on a/h for a right.
5. FEN rank with 9 squares (`8/Pp7/…`) was accepted with pieces silently shifted; the result had touching kings and the search **crashed** (segfault). Placement must be 8×8; the side that just moved must not be in check; no pawns on the first/last rank.
6. FEN without a white king (`R3k2R`) → setFen looked up a missing king square (UB; assertion in Debug). Exactly one king per side is checked before setFen.
7. The test position `kq-edge` in `test_search.py` was itself impossible (black in check with white to move); replaced by the legal `k7/8/1K6/8/8/8/7Q/8 w`.

**Evidence so far (2026-11-19):**
- `tests/test_uci_compliance.py` (65 tests, stable over 3 runs); `uv run pytest -m "not slow"` → all pass; ruff, ruff format, mypy strict clean; build 0 warnings.
- fastchess `--compliance` (v1.8.3-alpha): **all 40 steps passed**.
- `bench` unchanged: **1,221,316** nodes in Release, RelWithDebInfo and Debug+assertions (depth 7: 151,813 in all three), so none of this changes search.
- Mutation check: 5/5 protocol mutants caught by the tests (ponderhit clock reset, no time stop while pondering, overhead on movetime, 960 notation, ponderhit consumed once); 6/7 validation mutants caught by tests, the 7th (move-text shape) by the fuzz corpus replay (an OOB read does not crash a Release build); 1 unreachable check (castling side, which chess-library derives itself) removed.
- Fuzzing (standalone driver, `_GLIBCXX_ASSERTIONS`, asserts on): JSON reader 20,000,000 + 1,000,000 mutated inputs, no finding; command handler: found the bugs above (seeds 1, 11, 21, 31), then after the fixes **150,000** mutated scripts (seeds 31, 41, 51; about 10 ms each with engine construction) with no crash, assertion or hang.
- Deviation from the DoD wording: the option tests live in `tests/test_uci_compliance.py`, not `tests/test_engine_uci.py`.

**DoD:** 500 GUI games with pondering and 0 time losses or illegal moves; sanitizer job and fuzzers green in CI; every standard option listed above covered by a test in `tests/test_engine_uci.py`.

---

## Milestone 9 — Modern search (speed, pruning, histories, Lazy SMP)

Every task below lands only with an SPRT pass (M7 protocol) recorded next to it, plus the new `bench` signature.

- [ ] Speed: search-only evaluation path without filling `EvalTrace` (`core/src/evaluator.cpp:254` fills it on every call); static eval stored in the TT; pawn-structure hash table. Equality test: the fast path returns exactly `EvalTrace::total_stm` on the 50 M2 FENs
  - *Measured first (2026-11-19, `bench depth 12`, 3,527,417 nodes):* evaluation is **about 40 %** of search time (calling it twice per node: 1,713 → 2,399 ms). Filling the trace costs **nothing measurable**: with the feature counts written to an unread local array instead, bench time is unchanged (1.93 M nps either way, GCC removes the dead stores). A separate "fast path" is therefore dropped; the cost is in computing the terms, not in tracing them.
  - [x] Pawn-structure cache (ARCHITECTURE §4): 16,384 entries keyed and verified by both pawn bitboards, raw score per colour, owned by the searcher; traced evaluations bypass it. **Bench unchanged** at depth 7 / 10 / 12 (151,813 / 1,221,316 / 3,527,417), so no SPRT is needed. Speed, 8 interleaved `bench depth 12` runs against `dfdb5ec`: 1,724 → 1,622 ms mean, **+6.3 %**. New test `test_search_does_not_depend_on_earlier_searches` (50 M2 positions searched to depth 6 in order and in reverse after `ucinewgame`, identical move, score, nodes and PV). Mutation check: verifying only the white pawn set (bench 1,217,901) and returning White's cached score for Black (bench 1,152,300) both fail that test and change bench
  - [ ] Static eval in the TT — *measured, deferred*: only **7.7 %** of evaluations happen at a TT hit (238,691 of 3,092,731 in `bench depth 12`), so the ceiling is about 3 % of search time. The entry is 16 bytes (15 used); two more bytes either grow it to 24 (a third fewer entries, different search) or need the generation cut to 6 bits (different ageing after 64 searches). Either way it changes search and needs an SPRT; worth revisiting once qsearch stores TT entries
- [ ] Pseudo-legal move generation with lazy legality checks in `negamax`/`qsearch`
  - *Measured first (2026-11-19, `bench depth 12`, pawn cache on, best 3 of 4 runs):* generating the legal moves a second time at every node costs **+79 ms of 1,591 (5.0 %)** in `negamax` and **+21 ms (1.3 %)** for the qsearch captures (node counts unchanged). Legal generation is therefore about 6 % of search time, and the pseudo-legal saving is only a part of that: low priority next to evaluation (about 40 %)
  - *Measured again (2026-11-23, `bench depth 12`, 1,442,968 nodes, temporary counters):* `negamax` generates the full list 315,702 times and qsearch the captures 222,597 times. Lazy generation (TT move first, generate only when it does not cut) would skip **49,641** of the full generations (15.7 %), about **0.8 %** of search time; chess-library has no pseudo-legal generator, so a full pseudo-legal path means our own move generator for at most the 6 % above. Lazy generation also changes move order (histories updated in the TT move's subtree rescore the other moves), so it would need an SPRT that cannot resolve a gain this small. **Deferred** as not worth it
- [ ] Pruning and reductions: futility pruning, SEE pruning of quiet moves and captures in the main search, internal iterative reductions (IIR), ProbCut, "improving" flag feeding RFP/LMP/LMR
  - [x] IIR, improving (RFP/LMP/LMR), futility, SEE pruning — `87e68c4`, bench 1,305,464 → **271,554**. SPRT STC [0, 5] vs `e19a372` (2026-11-20, `.cache/matches/20261120-075547-*`): **H1** after 456 games, pentanomial [2, 26, 82, 81, 37], **+97.7 Elo** (95 %: +75.6 … +120.7), LLR 4.11 (fastchess 2.96, verdicts agree). Coaching fixtures re-done in `7ba5c22` (one position per motif, same explanation at depths 7–10); allocation test at depth 12
  - [ ] ProbCut — written on branch `m9-probcut` (`50fc83f`, PROBCUT_MIN_DEPTH 5, margin 200; bench 247,731 → 275,683). It shifted the `bxc3` coaching fixture (psqt −46 overtook pawn_structure −36 at depth 8); the fixture was strengthened in `e05f485` (same explanation at depths 7–12 on three builds). SPRT STC [0, 5] vs `e05f485` (2026-11-21/22, `.cache/matches/20261121-141855-*`): **no verdict, stopped by hand** after 19,300 games (27 h), pentanomial [672, 2194, 3775, 2303, 706], **+3.2 Elo** (95 %: −0.3 … +6.7), LLR 1.06 (fastchess 1.06). The true gain sits near the middle of [0, 5], where SPRT can run indefinitely. **Not merged** (user, 2026-11-22); revisit after singular extensions are on master, with a tuned margin
- [x] Extensions: singular extensions (plus double/negative extensions)
  - Written on branch `m9-singular` (`44a997f`): SE from depth 8, β_s = tt_score − 2·depth at depth (depth−1)/2, double extensions capped at 6 per path, multi-cut, −1 extension; bench 247,731 → 500,127. SPRT STC [0, 5] vs `363fd4e` (2026-11-21, `.cache/matches/20261121-130427-*`): **H1** after 860 games, pentanomial [9, 81, 184, 116, 40], **+39.4 Elo** (95 %: +24.0 … +54.9), LLR 3.03 (fastchess 2.97, verdicts agree). Merged into master as `b7b7d58` (2026-11-22; one conflict in `search.hpp` constants, bench **500,127** as on the branch)
- [x] Histories: history gravity update, capture history, counter-move and continuation history (1 and 2 ply); history-adjusted LMR
  - `e19a372`, bench 1,221,316 → **1,305,464**. SPRT STC [0, 5] vs `1373a4f` (2026-11-20, `.cache/matches/20261120-055008-*`): **H1** after 1,434 games, pentanomial [39, 136, 283, 182, 77], **+29.6 Elo** (95 %: +16.5 … +42.9), LLR 3.03 (fastchess 2.96, verdicts agree). Two earlier runs were interrupted (1,607 and 1,175 games, both about +8 Elo, no verdict)
- [x] Correction history (pawn-structure keyed static-eval correction)
  - `1f7613b`: bench 271,554 → **247,731**; pruning eval only (qsearch stand-pat stays raw, so leaf scores equal `EvalTrace`); 584 tests green, clang-tidy clean. SPRT STC [0, 5] vs `87e68c4` (2026-11-20, `.cache/matches/20261120-083523-*`): **H1** after 3,268 games, pentanomial [91, 353, 659, 401, 130], **+13.4 Elo** (95 %: +5.0 … +21.8), LLR 2.96 (fastchess 2.95, verdicts agree)
- [x] Time management: soft limit scaled by best-move stability and score drop
  - Written on branch `m9-time` (`bfe2bfb`): scale = (150 − 13·stability)·drop/100, drop clamped to [90, 160], stability capped at 5; a single legal move is played after depth 1 (test: 1,739 ms before, instant after). Bench unchanged (247,731). SPRT STC [0, 5] vs `6da70ab` (2026-11-21, `.cache/matches/20261121-094425-*`): **H1** after 2,346 games, pentanomial [53, 253, 483, 295, 89], **+16.9 Elo** (95 %: +7.2 … +26.6), LLR 2.97 (fastchess 2.95, verdicts agree). Two earlier runs were stopped by the low-memory guard (2,880 games, +12.3 ± 8.6, LLR 2.57; 440 games). Merged into master as `1ae4414` (2026-11-22, bench 247,731 unchanged)
- [ ] Lazy SMP behind `Threads` with a shared lock-free TT; determinism tests keep `Threads=1`; scaling measured by SPRT 1 vs 2 vs 4 threads
  - Written on branch `m9-smp` (`c755c9f`): `Threads` 1–64, helpers search infinite with MultiPV 1, TT slot = two relaxed atomics {key^data, data}; only `go` uses threads (`bench`, `analyze_move` stay single-threaded and deterministic). Tests: mates with 4 threads, infinite + stop < 0.5 s, 30 short searches, bench/analyze_move independent of `Threads`. `0c658ad`: `tools.match --dev-threads/--base-threads`. In campaign `2026-11-22` (`tools.campaign`): non-regression SPRT [−5, 0] at 1 thread vs `363fd4e` (`smp-nonreg`), then 4 vs 1 threads (`smp-4v1`, gainer; DoD: ≥ +100 Elo)
- [ ] Merge the passing branches into master **one at a time** (all four start from `363fd4e`; SE and ProbCut both change depth and may interact): after each merge, a short non-regression SPRT [−5, 0] and the coaching tests
  - 2026-11-22: `m9-time` → `1ae4414` (bench 247,731), `m9-singular` → `b7b7d58` (bench 500,127). On `b7b7d58`: build 0 warnings, clang-tidy clean on `search.cpp`, ruff/format/mypy clean, **595 passed** (coaching fixtures included). Open: non-regression SPRT [−5, 0] of `b7b7d58` vs `44a997f` (SE alone; checks the time-management × SE interaction), job `time-se-nonreg` of campaign `2026-11-22`; `m9-smp` after its own SPRT
- [ ] Tune the constants of the new techniques (SE margin and depth, ProbCut margin, time-management factors), one SPRT per change
- [x] Unit tests for the M9 search changes where a behaviour can be pinned (most are covered only by SPRT and the general suite; time management and Lazy SMP have their own)
  - 2026-11-23: UCI option `SearchFeatures` (ARCHITECTURE §4, "Feature switches") turns `rfp`, `nmp`, `iir`, `se`, `lmp`, `futility`, `see_pruning`, `lmr`, `correction`, `aspiration` off one by one (bench always with all on; unchanged 500,127). `tests/test_search_features.py` (21 tests, 5 s): each of the 7 prunings shrinks the depth-9 trees of 5 positions, SE/correction/aspiration change them, SE does nothing below depth 8, the null move is never tried without pieces (identical trees in a pawn ending), Qxf7# is found under 5 switch sets, bad values are errors, setting the option clears TT and histories. Mutations (unwired nmp/se/iir switch, SE from depth 6) each fail a test. It also enables ablation SPRTs without rebuilding: `--dev-option SearchFeatures=all,-se`
- [ ] Re-run all M3 tactical tests (mates 11/11, WAC subset) and the M4/M5 coaching tests after each change: explainability must not regress

**DoD:** cumulative SPRT-verified gain over v0.1.1 recorded with the M7 gauntlet rating; 4-thread scaling ≥ +100 Elo over 1 thread at STC; all existing tests green.

**DoD status (2026-11-20, master `6da70ab`, bench 247,731):**
- Cumulative SPRT STC [0, 5] vs `v0.1.1` (`.cache/matches/20261120-151310-*`): **H1** after 474 games, pentanomial [7, 14, 59, 87, 70], **+155.5 Elo** (95 %: +129.2 … +183.6), LLR 5.51 (fastchess 2.95, verdicts agree).
- Gauntlet (`.cache/matches/20261120-155218-gauntlet-6da70ab0`): Stash 19/21/25, 200 pairs each at 10+0.1, `noob_3moves.epd`, concurrency 4, 1,200 games, 0 unpaired. Scores 93.0 / 80.9 / 48.4 %; **about 2937 CCRL Blitz (95 %: 2907–2967)**, σ_stat 10.9, σ_anchor 10.6; Stash 19 flagged (outside [0.1, 0.9]). Up from 2750 for `dfdb5ec`; the next gauntlet needs an anchor near 3100.
- Open: the 4-thread scaling SPRT (Lazy SMP is still to land); a long-time-control check (see Release 0.2.0).

---

## Release 0.2.0 — "strength release" (M7, M8 and the merged part of M9)

From the 2026-11-20 review (master `6da70ab`; CI run 44744542711 green in all five jobs).

- [x] CI reads the expected sanitizer bench from the last `Bench:` line in the history instead of a hard-coded number (`363fd4e`; run 44742082499 had failed on 1,221,316 vs 247,731 and skipped pytest under ASan/UBSan)
- [x] User guide in Russian, `docs/GUIDE.md` (build, use, test, measure, release, deploy), kept current by `tests/test_docs.py` and the `CLAUDE.md` §5 rule (`fd5c943`, pushed 2026-11-20)
- [x] **Blocker:** `README.md` rating and bench: replace 2750 (`dfdb5ec`) with the latest gauntlet (2937, 95 %: 2907–2967 for `6da70ab`, or a re-run on the final master if M9 branches merge) and the command to reproduce it
  - 2026-11-23 (`811f75a`): README states the latest measured rating, about 2937 (2907–2967) for `6da70ab` with its anchor table and reproduce command, and names the later SPRT gains (time management +16.9, singular extensions +39.4, self-play, not CCRL) separately instead of adding them up; the release gauntlet replaces the paragraph. Example outputs re-run (the bot example now plays from the shipped human book; the coach example gained a `threats` cause)
- [x] **Blocker:** version 0.2.0 in `pyproject.toml`, `regence_sdk.__version__` and the engine `id name` (CI checks they match); release notes: strength change, new bench, maximum `Threads`
  - 2026-11-23 (`811f75a`): 0.2.0 in all three places, `test_versions_are_consistent` green, `id name Regence 0.2.0`; release notes in the new `CHANGELOG.md` (strength, bench 500,127, `Threads` stays 1, uncalibrated bots, new seed behaviour), marked unreleased until the checks below
- [x] **Blocker:** honest bot description: README and release notes state that `TargetElo` levels and `club_1400` are not calibrated and that bots got stronger with M9 (or the bot presets are held back until M11)
  - 2026-11-23 (`811f75a`): README «Bot levels are not calibrated yet» and the CHANGELOG say that `TargetElo`, `UCI_Elo` and `club_1400` are not calibrated, play stronger than in 0.1.1, and that the same seed gives other moves than in 0.1.1
- [x] Long-time-control check: master vs `v0.1.1` at 40+0.4, non-regression bounds [−5, 0] (aggressive pruning can win at STC and lose at LTC; about one night on this laptop)
  - 2026-11-27 (work PC, Ryzen 5 5600, concurrency 8; campaign `2026-11-24-release-0.2.0`, job `ltc-nonreg`, `811f75a` vs `83dfddf` = `v0.1.1`, 40+0.4): **H1** after 400 games (one chunk, about 40 min), pentanomial [0, 8, 25, 104, 63], **+217.3 Elo** (95 %: +191.7 … +245.3), LLR 11.01, bench 500,127 vs 1,221,316. No loss at the long time control; the gain is of the same order as at STC (+155 for `6da70ab`). Results on branch `sprt-results`
  - 2026-11-23: queued as job `ltc-nonreg` of campaign `2026-11-24-release-0.2.0` (`811f75a` vs `v0.1.1` = `83dfddf`, 40+0.4, [−5, 0]; binaries on `sprt-engines`). Runs after the campaigns `2026-11-22` and `2026-11-23` unless started alone: `uv run python -m tools.campaign run --campaign 2026-11-24-release-0.2.0`
- [x] SPRT the four M9 branches (`m9-time`, `m9-singular`, `m9-probcut`, `m9-smp`); what passes ships in 0.2.0
  - 2026-11-23 decision proposed: 0.2.0 ships what is merged (time management, singular extensions); ProbCut did not pass, Lazy SMP (and Syzygy, Texel) wait for the work PC and go into 0.3.0, so the release does not wait for them
  - 2026-11-24 decided (user): 0.2.0 ships time management and singular extensions; Lazy SMP (`m9-smp`) and Syzygy (M12) go into 0.3.0, so `Threads` stays 1 and `SyzygyPath` is absent in 0.2.0. Texel weights (M10, `m10-texel`) go into 0.3.0 as well (decided 2026-11-24): 0.2.0 keeps the hand-set evaluation weights
- [x] Re-run the gauntlet on the final master with a stronger anchor (about 3100 CCRL Blitz): Stash 19 is no longer informative (93 %), Stash 25 is at 48 %
  - 2026-11-27 (work PC, campaign `2026-11-24-release-0.2.0`, job `release-gauntlet`, `811f75a`, bench 500,127, 10+0.1, `noob_3moves.epd`): **about 2971 CCRL Blitz (95 %: 2937–3006)** after 800 games; Stash 21 (2713) 81.0 %, pentanomial [4, 10, 32, 42, 112]; Stash 25 (2932) 56.1 %, [18, 36, 64, 43, 39]; σ_stat 12.2, σ_anchor 12.7, no anchor flagged. Done without a 3100 anchor (none with a verified rating yet, moved to M19); Stash 25 stays informative. README and CHANGELOG updated; results on branch `sprt-results`
  - 2026-11-23: queued as job `release-gauntlet` of the same campaign: `811f75a` vs Stash 21 and 25, 200 pairs each. No anchor near 3100 yet: adding one needs a verified CCRL Blitz rating and a pinned commit (with TODOME 5 on anchor binaries); Stash 25 (2932) stays informative if 0.2.0 scores below 90 % against it. The work PC builds the anchors with gcc unless their binaries go on `sprt-engines` (TODOME 5)
- [ ] Tag, CI artifacts, `SHA256SUMS`, GitHub release (steps in `docs/GUIDE.md` §9)

## Technical debt and risks (2026-11-20 review)

- [ ] Coaching explanations depend on the search tree: keep fixtures "by motif" (stable across depths 7–12 and builds) and run the coaching tests on every M9–M10 commit
- [ ] All anchors are one family (Stash), so their rating errors are correlated: add at least one anchor of another family to the gauntlet
- [x] Command-handler fuzzing is slow in CI (about 7k runs in 4 min, one engine per run): schedule a long local run, or reuse one engine across inputs
  - 2026-11-23: the time went into constructing each input's engine: the `Searcher` built a 16 MB table and then `setoption name Hash value 1` rebuilt it at 1 MB. `UciEngine(hash_mb)` and `Searcher(hash_mb)` now size the table once; the fuzz target asks for 1 MB. Locally 3,000 runs 37.2 s → 5.6 s (6.6×; construction alone was 17.6 of 19.4 s after the first half of the fix), 20,000 runs in 28 s. Inputs still get a fresh engine each (reproducible findings). Windows CI now runs 30,000 inputs instead of 5,000; the Linux job is time-bounded and simply gets through more. Bench unchanged (500,127)
- [ ] Matches run on one 6-core / 16 GB laptop (two SPRTs killed by low memory): keep concurrency ≤ 4 and nothing heavy in parallel; move M10/M11 to a machine with more cores
  - 2026-11-22: interrupted runs on the laptop (ProbCut stopped after 19,300 games, the SMP run lost to the laptop being needed) → **SPRTs no longer run on the laptop**. `tools.campaign` (ARCHITECTURE §9.6) plays a campaign file on another machine from one command: prebuilt engines from branch `sprt-engines`, resumable 400-game chunks, verdict over all chunks, results pushed to branch `sprt-results`. Verified end to end on a scratch clone with a local origin (engine fetched from the branch and SHA-checked, results pushed, a run killed mid-chunk resumed and kept its 6 games). Campaign `2026-11-22`: `syzygy-nonreg`, `smp-nonreg`, `smp-4v1`, `time-se-nonreg`
- [ ] Commit `87e68c4` on master fails the tests (fixtures fixed in the next commit), which hurts `git bisect`: history is kept, but from now on a search commit lands together with its test updates
- [ ] TDD red phase was often after the fact in M1–M3 (mutation checks compensate): write the failing test first for every new task
- [x] SDK pipe desync after a read timeout (`regence_sdk/engine_client.py`, `_readline`): the engine keeps searching and later prints its answer, so the next command can read a stale `<keyword> {json}` of the previous request. Fix: on timeout mark the client poisoned, `kill()` the process, raise `EngineError`; every later call raises until `restart()` (or `auto_restart=True` restarts once). Test: a `go infinite`-style hang with a 0.1 s timeout, then `analyze_move` on another FEN must never return the old position's result
  - 2026-11-23: ARCHITECTURE §7 "Pipe integrity" first. A read that does not complete (timeout, cancellation of the awaiting task, engine exit) poisons the client: the process is killed at once, `running` is False, every later command raises `EngineError` naming the cause without touching the pipe; an `error {...}` line does not poison. `EngineClient.restart()` starts a fresh process with the constructor settings (no `auto_restart`: silently replaying options and personality would hide the failure). `tests/test_stress.py` +4 tests (timeout during `analyze_move` depth 40 with a 0.3 s timeout → process gone, 4 later calls refuse after a 0.5 s wait; cancelled `go`; illegal move keeps the client; `restart()` after poisoning and on a healthy client, answer is for the new FEN). Red phase: 3 failed for the right reason (`running` stayed True, no `restart`). Mutations (no kill, `_require` ignores the poison, cancellation not poisoning) each fail a test. `docs/GUIDE.md` recovery advice updated. 888 tests green; C++ untouched
- [x] `Searcher::set_personality` marks the TT dirty even when the weights do not change, and `analyze_move` swaps to neutral and back, so every analysed move starts cold. Fix: dirty only on a real change, or keep a separate neutral TT for analysis; measure the nodes of a 40-move `coach_game` before/after (target ≥ 30 % fewer), coaching results stay deterministic for a fixed command sequence
  - 2026-11-23: `Personality::same_search_scores` (weights, aggression, caution, contempt: the only fields the evaluator and the draw score read); `set_personality` marks the TT dirty only when they differ (ARCHITECTURE §4 TT row, §6). Measured with `analyze_move` depth 10 MultiPV 3 over the 304 plies of the 4 test games (`tests/data/fastchess_games.pgn`, one client per game): **41,182,169 → 33,544,883 nodes (−18.5 %), 22.9 → 17.4 s (−24 %)**. The ≥ 30 % node target is **not met**: the same analysis repeated saves only 16 %, because MultiPV by exclusion and the forced played-move search overwrite much of the table (follow-up below). Trade-off, documented in `docs/GUIDE.md`: an analysis now depends on the earlier commands of the process (same sequence → same results, tested); `new_game()` gives the history-independent result (tested equal to a fresh process). `tests/test_uci_extensions.py` +7 tests (equal swap and rename keep the TT; each of weight, ks_own, ks_enemy, contempt alone clears it, node-for-node equal to a fresh process; consecutive analyses reuse the table; sequence determinism). Red phase: 2 failed for the right reason. Mutations dropping each of the four fields from the comparison each fail a test. Bench unchanged (500,127): `bench` clears per position and game play never re-sends an equal personality, so no SPRT is needed. 895 tests green, clang-tidy clean
- [ ] Follow-up of the TT item: (a) an engine with a styled personality still analyses cold (two real swaps per `analyze_move`): a separate neutral TT for analysis, memory cost = one more `Hash`; (b) the repeated-analysis saving is only 16 %: check how the forced `searchmoves` search and MultiPV exclusion replace entries, then decide whether the original ≥ 30 % target is reachable
- [x] Bot sampling (ARCHITECTURE §5.3) exists twice, in `uci_ext.cpp` and in `regence_sdk/bot_selector.py`, with no parity test. Fix: one portable sampler (own SplitMix64/xoshiro + inverse CDF over sorted candidates, no `std::discrete_distribution`/`std::uniform_real_distribution`), the same algorithm in Python; golden test: 1,000 (candidates, Elo, complexity, seed) cases give identical choices in the engine and the SDK
  - 2026-11-23: spec first (ARCHITECTURE §5.5 "Portable sampler", §6.2 `bot_sample`). `core/include/bot_sampler.hpp` (`BotRng` = SplitMix64, `boltzmann_weights`, `sample_index`) used by the engine's bot `go` and book moves; `SplitMix64`, `boltzmann_weights`, `sample_index` in `regence_sdk/bot_selector.py` with the same arithmetic (plain left-to-right sums, not `fsum`). One draw per bot move on both sides, also for a single candidate (the engine used to skip it). `BotSelector` keeps a separate `random.Random(seed)` for the time noise only. New diagnostic command `bot_sample` (weights or §5.3 inputs, 17-digit output) for parity tests; fuzz seed `fuzz/corpus/uci/bot_sample.txt`, `fuzz_uci` 20,000 runs clean. Tests (`test_bot_personalities.py` +17): SplitMix64 known answers for seed 0, inverse-CDF rules, **1,000 random cases with identical weights (exact) and choices in engine and SDK**, 200 book-weight cases, 10 bad inputs, engine bot choices predicted from its candidates and the seed-99 stream (6 moves, 3 different moves chosen), a draw spent on a single legal move; `test_book.py` updated to the new stream contract. Mutations: no draw for a single candidate, SplitMix64 shift, cap off by one each fail a test; `<=` instead of `<` in the engine's inverse CDF survives (differs only when `u · total` equals a cumulative sum exactly; the SDK side has a boundary test). **Behaviour change:** the same `BotSeed`/`seed` now gives other moves than before (new stream). Bench unchanged (500,127), clang-tidy clean, 913 tests green
- [x] Global mutable `g_params` (`core/src/evaluator.cpp`): move the parameters into an `Evaluator` instance owned by the engine, so two engines can live in one process (library use, unit tests). Bench unchanged
  - 2026-11-23: `Evaluator` is an instance with its own `EvalParams` (`params`, `set_params`, `evaluate`, `trace`, `coefficients` are members; `default_params`, `see_value`, `phase` stay static); each `Searcher` owns one (`evaluator()`, `set_eval_params()` replaces `params_changed()` and clears TT, histories and pawn cache); `UciEngine` goes through its searcher. ARCHITECTURE §10.2 updated. First C++ test outside the fuzzers: `tests/cpp/evaluator_instances.cpp` → `regence_selftest` (no framework, built with the engine, static on MinGW), run by `tests/test_cpp_selftest.py`: 8 checks (two evaluators with different pawn values, set_params, two searchers search different trees, the same two searches run concurrently in two threads give the same node counts). Red phase: did not compile against the old API. Mutation (evaluator reads the defaults instead of its instance) fails the self-test. **Bench unchanged (500,127)**, nps 1.56–1.59 M (was 1.56 M); clang-tidy clean, `fuzz_uci` 5,000 runs clean, 914 tests green. Note: branch `m9-smp` (Lazy SMP) will conflict where its helper threads construct searchers; each thread gets its own copy of the parameters
- [x] Coaching texts are Russian only — 2026-11-23: English added (`CoachInterpreter(language="en")`, `game_report(..., language="en")`, `regence-coach --lang en`); every phrase is one method of `RussianTexts` / `EnglishTexts` (`regence_sdk/coach_texts.py`), so a phrase cannot exist in one language only (test over the `CoachTexts` protocol). Russian output is unchanged (all earlier coach, PGN, report and CLI tests pass as they were); English gives the same verdicts and causes on the fixtures and contains no Cyrillic over 48 analysed moves

---

## Milestone 10 — Evaluation tuning (pure HCE)

- [x] Tuning dataset: positions from self-play (M7 harness) labelled with game results, quiet-position filter; generation script in `tools/`
  - `uv run python -m tools.dataset build` (ARCHITECTURE §10.1): every finished game of `.cache/matches` and `.cache/campaigns`, replayed with the new `replay quiet` (per ply: `check`, and `quiet` = not in check and the neutral quiescence search finds no capture beating stand-pat), ≤ 10 quiet positions per game after ply 8, seeded per file and game, deduplicated by the first four FEN fields, label = result for White. 2026-11-22 on this laptop: **425,355 positions** from 43,007 SPRT games (15 files, 0 unfinished, 0 illegal; 3,336,801 candidates, 4,345 duplicates; labels 1.0/0.5/0.0 = 145,184/156,186/123,985), 10 min on one core, 25 MB in `.cache/dataset/positions.txt` (not committed). `tests/test_dataset.py` 7 tests + `test_replay_marks_checks_and_quiet_positions`; mutations (no quiet filter, no skipped plies, unseeded RNG) each fail a test
- [x] Texel / gradient-descent tuner for all HCE parameters (PSQT, feature bonuses), written from scratch; tuned values must keep exact `EvalTrace` decomposition and mirror symmetry (M2 tests unchanged)
  - `4df629f`: the 429 tunable constants are one `{mg, eg}` vector (`core/include/eval_params.hpp`, 30 groups); `eval_params [set|reset]` and `eval_coeffs` (ARCHITECTURE §10.2). The evaluation stays exact and symmetric by construction (every constant still goes through the same `EvalTrace` terms); `tests/test_eval_params.py` checks the linear model against the evaluator on 50 positions (< 8 cp), mirrored coefficients, and that each group moves `total` by count·Δ. Bench unchanged.
  - `8fb1671`, `97ad0ab`: `tools/tune.py` (ARCHITECTURE §10.3–10.4): `coeffs` (425,355 positions in 73 s), `fit` (K by golden section, full-batch Adam, exact gradient, 10 % hold-out, `--l2`), `apply` → `core/src/eval_params_default.inc`, now the only source of the default values. `tests/test_tune.py` 10 tests (gradient vs finite differences, K recovery, recovery of known parameters, defaults file consistent with the engine); mutations of gradient, Adam step, golden section and hold-out each fail a test.
  - 2026-11-23 fits on this laptop (one core): no L2, 2,000 epochs, 850 s: MSE 0.09281 → 0.08797 (hold-out 0.09270 → 0.08795), but rare parameters went extreme (+624 mg for a king square seen in 409 positions, queen 1025 → 1420). `--l2 1e-8`, 1,000 epochs: 0.08873 / hold-out 0.08861, every change ≤ 59 cp, scale 0.995 → the SPRT candidate `d391f02` on branch `m10-texel` (bench 419,360). `--l2 1e-7`: hold-out 0.08983, changes ≤ 17 cp.
- [ ] SPRT: tuned vs hand-set parameters
  - Queued as job `texel-gainer` of campaign `2026-11-23` (gainer [0, 5], `d391f02` vs `03ac4cf`; binaries on `sprt-engines`). If it passes: update the six tests that pin old values or depend on them (see the commit message of `d391f02`), re-check the coaching fixtures, merge
  - Coaching with the candidate (`d391f02`), 2026-11-23: 30 of 32 coaching tests pass. `test_blunder_hanging_queen` still finds the lost queen, but the forced line changed and the text says «вы отдаёте ферзя и коня за слона — примерно на 9 пешек меньше» instead of «теряете ферзя»; in `test_positional_mistake_pawn_structure` the main cause becomes mobility instead of pawn structure. If the SPRT passes, both fixtures need new positions or wider expectations ("by motif")
- [x] **NNUE decision (user, 2026-11-20): (a) pure HCE.** Explanations describe exactly the evaluation that plays; about 2950 CCRL Blitz is judged enough for amateurs, masters and grandmasters. No NNUE or hybrid work is planned; recorded as invariant 4 in `ARCHITECTURE.md` §3.4

**DoD:** tuned HCE passes SPRT against the hand-set one; exact `EvalTrace` decomposition and mirror symmetry unchanged; coaching tests green.

---

## Milestone 11 — Bot calibration against real strength

- [ ] Calibration gauntlets: each `TargetElo` level (e.g. 800, 1200, 1600, 2000, 2400) played against anchors of known rating (M7 anchors, plus Regence at fixed node limits mapped to the anchor scale)
  - 2026-11-23: infrastructure: campaigns accept gauntlet jobs (ARCHITECTURE §9.6: engine + options vs anchors, resumable chunks, rating fitted over all pairs, results on `sprt-results`); end-to-end run of a `BotMode=true, TargetElo=2000` bot against two anchors in a scratch clone. Open: anchors below 2000 for the low levels (see TODOME), then the calibration campaign itself
  - 2026-11-23: draft `tools/campaigns/drafts/m11-calibration.json`: `BotMode` at `TargetElo` 2000 / 2400 / 2800 with the human book (pinned by SHA-256 through the new campaign `files`, path through `{repo}`) against the five Stash anchors, 200 pairs each, every game from the initial position (`openings: startpos`). Not queued: the work PC would have to build the anchors with gcc unless their binaries go on `sprt-engines` (TODOME 5)
- [ ] Fit the parameters of the temperature and blunder-cap formulas (ARCHITECTURE §5.3) so the measured rating matches the target within ±100 Elo at every level; update the spec with the fitted constants
- [ ] Re-check each preset (`tal_attacker`, `petrosian_iron`, `capablanca_clarity`, `kasparov_dynamic`, `club_1400`): measured rating recorded; `club_1400` within ±100 of 1400
- [ ] Style persistence after calibration: Tal vs Petrosian statistical test still passes with the fitted constants
- [x] Human-likeness check (optional): move-matching rate against a public human-games dataset at the matching rating band, compared with a plain node-limited engine
  - 2026-11-23: `tools/humanlike.py` (ARCHITECTURE §5.7, `tests/test_humanlike.py` 8 tests): human moves sampled from Lichess games after the book's 16 plies, one neutral analysis per position (depth 8, MultiPV 6), scored for every `TargetElo` by the bot's probability of the human move and by the Brier score (proper scoring rule). First run, 4,000 positions (1,000 per band, Lichess 2025-01, 2 min 14 s): the plain engine matches 34.5 / 39.6 / 42.7 / 41.7 % of human moves (<1400 / 1400–1799 / 1800–2199 / 2200+), the human move is among the 6 candidates in 75–82 %; the bot's matching rate falls with lower `TargetElo` (800: about 20 % in every band). By Brier the closest model is `TargetElo` 1200 for <1400 and 1600 for every other band: the model's spread changes much faster with `TargetElo` than the spread of human choices changes with rating. Input for the temperature fit (next task) and TODOME 8
- [ ] Human opening book per rating band: built by a `tools/` script from the Lichess open database (CC0, database.lichess.org), moves with their frequencies per band (e.g. 800–1200, 1200–1600, …), a compact file shipped with the SDK (tens of MB, not a database); the bot plays from the book of its `TargetElo` band, then hands over to search. Calibration gauntlets are played with the book on
  - 2026-11-23: infrastructure (ARCHITECTURE §5.6): `tools/book.py build` streams PGN files or URLs (.pgn, .gz, .zst), filters rated standard games of blitz or slower, replays the first 16 plies through the engine and counts moves per band of the mover's rating; binary book file shared by Python and the engine (`BookFile`, `book [elo N]`); engine bots (`BotMode`, `UCI_LimitStrength`) and `BotSelector.choose_move` play book moves in proportion to their counts with the bot's seed. `tests/test_book.py` 35 tests, new fuzz target `fuzz_book` (500,000 runs clean); 830 tests green, bench unchanged (500,127). Open: the band ↔ `TargetElo` mapping (calibration, see TODOME)
  - 2026-11-23: shipped `regence_sdk/books/human.rgbook` (3.8 MB, sha256 `d9eafef4…63f36e57`, in the wheel): `tools.book build https://database.lichess.org/standard/lichess_db_standard_rated_2025-01.pgn.zst --max-games 2000000` (defaults: bands 1000/1400/1800/2200, 16 plies, min count 5) in 9 min 42 s (3,437 games/s): 1,255,753 games used, 741,326 skipped (bullet, unrated, variants), 0 illegal; 236,732 moves (bands <1400 / 1400–1799 / 1800–2199 / 2200+: 58,816 / 91,601 / 73,709 / 12,606). Sanity: start position e4 67 % / d4 21 % below 1400, e4 49 % / d4 31 % / Nf3 8 % / c4 7 % from 2200; Italian after 3.Bc4: ...h6 16 % below 1400, Nf6 51 % / Bc5 42 % from 2200. The SDK loads it by default; 873 tests green

**DoD:** a calibration table (target vs measured rating with error bars) in this file and in `README.md`; every level within ±100 Elo; all M5 bot tests green.

---

## Milestone 12 — Syzygy endgame tablebases

Exact results for positions with up to 7 pieces: the engine stops misplaying simple endgames and the coach can state "theoretical draw / win" as a fact.

- [ ] Probing with Fathom (MIT; pinned by commit like `chess-library`, notice in `THIRD_PARTY_NOTICES.md`): WDL in search (cutoffs with TB scores), DTZ at the root (move choice that keeps the win under the 50-move rule)
- [ ] UCI options `SyzygyPath` and `SyzygyProbeLimit`; `info tbhits`; files are never shipped, the user downloads them (`docs/GUIDE.md`: 3–5 pieces about 1 GB, 6 pieces about 150 GB, 7 pieces about 17 TB; https://tablebase.lichess.ovh/tables/standard/)
- [ ] Coaching: `analyze_move` and the coach report a tablebase result (win/draw/loss and distance) when the position is in the tables; the `EvalTrace` explanation stays for positions outside them; Russian texts
- [ ] Tests on the 3–4–5 set (CI downloads and caches only the few files the tests need): known KPK/KRK/KQKR results, a position where only DTZ keeps the win, no change without `SyzygyPath` (bench unchanged)
- [x] SPRT with 3–4–5 tables vs without (non-regression at least)
  - 2026-11-27 (work PC, Ryzen 5 5600, concurrency 8; campaign `2026-11-22`, job `syzygy-nonreg`, binary `fc6bbfd` of branch `m12-syzygy`, `SyzygyPath` = the 290 files of 3–5 pieces vs none, STC 8+0.08, non-regression [−5, 0]): **H1** after 1,600 games, pentanomial [30, 168, 343, 215, 44], **+16.3 Elo** (95 %: +5.3 … +27.4), LLR 2.96; bench 500,127 on both sides. Results on branch `sprt-results`. The code is still on `m12-syzygy`, not merged
- [x] SDK: PGN import/export (`regence_sdk/pgn.py`): read a game into positions and moves for the coach, write a coached game back as PGN with the explanations as comments; round-trip test on the M7 match PGNs
  - Engine command `replay` (ARCHITECTURE §6.2): SAN or UCI per move, SAN matched against the SAN of every legal move (no SAN parser sees the input), UCI/SAN/FEN per ply and the outcome; `position` and `replay` share one start-position validator. SDK: `EngineClient.replay`, `regence_sdk/pgn.py` (`parse_pgn`, `write_pgn`, `replay_game`, `coach_game` with NAGs $6/$2/$4 and the Russian summary as a comment). `tests/test_pgn.py`: 36 tests incl. a round trip of 4 fastchess games from the M7 SPRT (`tests/data/fastchess_games.pgn`, comments per move, ≤ 80-character lines) and their replay to `PlyCount`; Scholar's mate coached at depth 6 flags 3...Nf6 as a blunder. Mutation checks: 4 engine and 8 SDK mutations each fail at least one test. New fuzz seed `fuzz/corpus/uci/replay.txt`

**DoD:** tablebase probing behind `SyzygyPath` with tests; bench unchanged when the option is empty; coaching states tablebase results in Russian; SPRT recorded.

---

## Roadmap after 0.2.0 — a coach and sparring partner for every level (2026-11-23 review)

Goal: one engine that (1) explains mistakes correctly and in words a player of that level understands, and
(2) gives a sparring partner that plays like a human of a chosen level from beginner to grandmaster, both
measured as strictly as playing strength is measured by SPRT. Strength is no longer the bottleneck (about 2937
CCRL Blitz is enough for every audience, user decision 2026-11-20); measurement, delivery and the human model are.

**Order and WIP limit.** At most two milestones open at once. Release 0.2.0 and the technical-debt fixes above
come first; then M13 (delivery) together with M15 (coach metrics, because M16 and M18 are judged by them); then
M16 and M17; M18 last, since it builds on both. M14 and M19 run in the background, one task at a time, whenever
the work PC is free for campaigns.

**North-star acceptance (all must hold at once, measured on one tagged release):**
- Sparring: every `TargetElo` level from 800 to 2800 (step 200) measured within ±100 Elo with 95 % intervals, on
  a scale anchored to real human ratings (M17), and the published table maps levels to FIDE ratings and
  Russian sports categories (разряды).
- Human-likeness: the bot model beats the current one (`tools.humanlike`, 2026-11-23 run) in Brier score in every
  Lichess band, and the human move is in the model's candidate set in ≥ 90 % of positions (now 75–82 %).
- Coaching: explanation stability ≥ 90 % and faithfulness ≥ 80 % on the golden set (M15); motif recall ≥ 80 % and
  precision ≥ 90 % on the tagged puzzle set (M16); texts adapted to the player's level (M18).
- Strength: no regression against 0.2.0 at STC and LTC (non-regression SPRTs).
- Delivery: `pip install regence-sdk` on Windows and Linux gives a working coach and bots with no extra steps.

The numeric targets above are first proposals; each is fixed in `ARCHITECTURE.md` before its milestone starts.

---

## Milestone 13 — Delivery and professional process

Users can install it, versions mean something, and the repository works without the author's memory.

- [ ] One version source: `VERSION` read by CMake (`id name Regence <ver>`), `pyproject.toml` (dynamic version) and `regence_sdk.__version__`; CI fails when they differ. Supersedes the manual 0.2.0 version blocker for every later release
  - 2026-11-27, part 1 done: `VERSION` file read by CMake (`project(... VERSION)` and the `REGENCE_VERSION` definition behind `ENGINE_NAME`; `#error` without it), `tools.release.read_versions` and `test_versions_are_consistent` compare `VERSION`, `pyproject.toml` and `regence_sdk.__version__`, so CI fails on a difference (pytest runs there). Build 0 warnings, `id name Regence 0.2.0`, 944 passed, ruff/mypy clean. Open: `pyproject.toml` dynamic version, which needs the scikit-build-core backend of the wheels item (uv_build has no dynamic version)
- [x] Protocol version: engine command `protocol` → `protocol {"version": N}`; `EngineClient.start()` refuses an engine with another major version (`EngineError` naming both). ARCHITECTURE §6 first
  - 2026-11-27: ARCHITECTURE §6.2 first; `protocol {"version":1}` in the engine, `EngineClient.protocol_version` / `protocol()`, `start()` refuses another major version or an engine without the command (kills the process, `EngineError` naming both versions). `tests/test_protocol_version.py` 5 tests; full default suite 944 passed in 61 s; ruff, format, mypy --strict clean; build 0 warnings; no search change, bench untouched. Note: the tests were written before the code but I did not run them red first
- [~] Platform wheels with the engine inside: scikit-build-core builds `regence_engine` with `REGENCE_PORTABLE=ON`, cibuildwheel produces `win_amd64` and `manylinux_2_28_x86_64` wheels; the SDK finds the bundled binary first, `REGENCE_ENGINE_PATH` still overrides. Test: fresh venv, `pip install <wheel>`, `regence-coach` on a PGN works with no environment variables
  - 2026-11-27: done differently from the plan, on purpose: `tools.wheel` adds the portable engine binary, which the same CI job already built and checked (static runtime, glibc ≤ 2.28), to the `uv build` wheel, sets the tag (`py3-none-win_amd64`, `py3-none-manylinux_2_28_x86_64`), the exec bit and `RECORD`; no scikit-build-core and no cibuildwheel, so no second compile and the shipped binary is the tested one; `uv sync` stays fast. SDK order: explicit path, `REGENCE_ENGINE_PATH`, `regence_sdk/bin/`, `build/bin/`. `tools.release` ships both wheels plus the sdist. `tests/test_wheel.py` 15 tests, one of them (slow) installs the wheel in a fresh venv and runs `regence-coach` on a PGN with no environment; `test_release.py` 26. 960 passed, ruff/mypy clean. CI steps added to both jobs (build the platform wheel, install it in a fresh venv, coach `tests/data/fastchess_games.pgn`) ran green on CI (run 46049177843, all five jobs; the release job is skipped without a tag). Open: the dynamic `pyproject` version (not possible with `uv_build`; the three versions stay checked by test and `tools.release check`)
- [ ] Release workflow on tag `v*`: wheels + sdist + standalone engine binaries, `SHA256SUMS`, build provenance (`actions/attest-build-provenance`), GitHub release with notes from `CHANGELOG.md`, PyPI trusted publishing (needs the PyPI project; user decision before the first upload)
  - 2026-11-24: job `Release (tag v*)` in `ci.yml` and `tools.release` (check / notes / package): runs only on a tag `v*` after all five jobs passed, checks tag = three versions and a dated CHANGELOG section (pre-release tags `-rc.N` may be undated), packs reproducible zip/tar.gz (executable bit kept), wheel, sdist, `SHA256SUMS.txt`, creates the release with notes from `CHANGELOG.md`; `tests/test_release.py` 25 tests. Dry run 2026-11-24: tag `v0.2.0-rc.1`, run 45440504280 green in all six jobs; pre-release with 5 files, `sha256sum -c` OK, Linux binary `-rwxr-xr-x`, the zipped engine answers `id name Regence 0.2.0`. Open: provenance runs only when the repository is public (private repositories need GitHub Enterprise), PyPI waits for the user's decision, platform wheels are the item above
- [x] `CHANGELOG.md` (Keep a Changelog), semantic versioning rules in `docs/GUIDE.md`: protocol or schema change = major, new command/option = minor
  - 2026-11-28: `CHANGELOG.md` follows Keep a Changelog since 0.1.0 (sections 0.1.0, 0.1.1, 0.2.0 unreleased with every visible change of M13–M15, request ids and `EnginePool` included; its header states the rules); `docs/GUIDE.md` §9 gained the table "which number to choose" (incompatible protocol/schema change or removal = major, minor before 1.0; new command/option/field/tool or protocol minor = minor; fix = patch) and the rule that every visible change goes into the unreleased section at once. `tools.release check` already refuses an undated section (test_release.py)
- [~] Repository hygiene: `master` only through PRs with required CI checks (branch protection), merged and stale branches deleted (about 20 local ones), `.clang-format` + pre-commit (ruff, clang-format, end-of-file, LF), Dependabot for GitHub Actions and `uv.lock`, `CONTRIBUTING.md`, `SECURITY.md`
  - 2026-11-27: done: `.clang-format` (matches the existing style; core, fuzz and `tests/cpp` formatted once, bench still 500,127, build 0 warnings), `.pre-commit-config.yaml` (pre-commit-hooks v6.0.0, ruff v0.17.5 = `uv.lock`, clang-format v23.1.5; all pinned, `fuzz/corpus`, books and generated `.inc` excluded), CI job `Pre-commit` (the release waits for it), `.github/dependabot.yml` (Actions and uv, weekly, grouped), `CONTRIBUTING.md`, `SECURITY.md` (private vulnerability reporting; it must be enabled in the repository settings), `tests/test_repo_hygiene.py` 9 tests; 969 passed. Not done, needs the user: branch protection with required checks (a GitHub setting) and enabling private vulnerability reporting. Branches: no local branch is merged into `master` any more (only `master` and the worktree branch `sprt-results` exist); the five remote branches (`m9-smp`, `m10-texel`, `m12-syzygy`, `sprt-engines`, `sprt-results`) are **not merged**, so none was deleted: the user decides. CI run 46051399159: all six jobs green, including the new `Pre-commit`
- [ ] Split the documents by purpose, without losing content: `ARCHITECTURE.md` → `docs/spec/` (one file per section, normative only), decisions → `docs/adr/NNNN-*.md` (pure HCE, no game database, offsite SPRTs, …), measurement history → generated table from `sprt-results` (`tools.campaign report`), `TODO.md` keeps open tasks plus one-line evidence with a link. `tests/test_docs.py` follows the new layout
- [~] Campaign results visible per PR: `tools.campaign` posts the verdict (Elo, LOS, pentanomial, games) as a PR comment or check, so a search/eval PR is merged on a recorded verdict, not on a note in this file
  - 2026-11-28: `tools.campaign verdict --campaign C --job J [--pr N --post]` (Markdown: verdict, games and pairs, pentanomial, Elo with 95 %, LOS (new `tools.sprt.los`), LLR and bounds, kind; gauntlets: rating, σ, anchor table; dev/base commits from the campaign file) and `tools.campaign history` → `docs/MEASUREMENTS.md` (generated, 6 jobs so far). Printing forces UTF-8 (a cp1252 console could not print − and …). `tests/test_campaign_report.py` 7 tests (red first), `gh` mocked. **Open:** posting is an outward action, so no comment was posted; the first one (PR #1, job `syzygy-nonreg`, H1) waits for the user: `uv run python -m tools.campaign verdict --campaign 2026-11-22 --job syzygy-nonreg --pr 1 --post`

**DoD:** a tagged release installs from PyPI (or the GitHub release) on Windows and Linux and coaches a PGN with no setup; versions checked by CI; `master` protected; docs split with `test_docs.py` green.

---

## Milestone 14 — Code architecture and test depth

- [x] Split `core/src/uci_ext.cpp` (1,635 lines): `protocol` (command parsing and dispatch), `analysis` (`analyze_move`, `analyze_position` as plain C++ functions returning structs), `bot` (the single sampler of the technical-debt task), `json_writer` (typed serializer, no string concatenation), `book`/`bench`/`perft` handlers. Behaviour, bench and all protocol tests unchanged; the fuzz targets link the new units
  - 2026-11-27: `uci_ext.cpp` (1,734 lines) became nine units, the largest 491 lines: `uci_ext.cpp` (loop, dispatch, `uci`, `setoption`, `go`), `uci_position.cpp` (`position`, `replay`), `uci_analysis.cpp` (request parsing of `analyse`/`explain`/`analyze_move`), `uci_bot.cpp` (`set_personality`, `book`, `bot_sample`), `uci_tools.cpp` (`eval_json`, `see`, `eval_params`, `eval_coeffs`, `bench`, `perft`); `analysis.cpp` (`analyze_position`, `analyze_move`, `explain_move` returning `PositionAnalysis`/`MoveAnalysis`/`Explanation`, and their JSON), `uci_parse.cpp` (tokens, numbers, UCI/SAN moves, FEN checks, SearchFeatures, limits), `personality_json.cpp`, `json_writer.cpp` (`JsonWriter`: commas, quotes and escapes placed by the writer; every JSON reply goes through it except the `EvalTrace` document, embedded as a raw value). The bot sampler stays the one in `bot_sampler.hpp`. Evidence: a 119-command protocol transcript (every extension and 45 error replies) is byte-identical before and after with only time/nps/allocation counts masked; bench 500,127; build 0 warnings; clang-tidy 23.1.4 clean; fuzz_json 2M, fuzz_uci 20k, fuzz_book 500k runs clean; 988 passed
- [x] C++ unit tests (doctest or Catch2, MIT/BSL, pinned by FetchContent) for SEE, evaluator terms, TT replacement, book lookup, JSON writer, the bot sampler; run in CI next to pytest
  - 2026-11-27: `regence_unit` (CMake option `REGENCE_UNIT_TESTS`, default on), doctest v2.5.3 pinned by commit `2d0a935` and fetched with git (the WinLibs CMake has no CA bundle for HTTPS downloads); `tests/cpp/unit_*.cpp`: 38 test cases, 20,645 assertions: JSON writer (separators, nesting, integer widths, bool overload, `%.4f`/`%.17g`, raw values, escapes), input parsing (integers, UCI/SAN moves incl. castling, disambiguation and promotion, every FEN check, SearchFeatures, limits, `set_personality` errors), SEE, evaluation decomposition and colour symmetry on 5 positions (mirrored FEN: total, per-term cp, features swapped), TT probe/replacement/generations, perft, book (load, bands, order, unknown position, bad bytes), SplitMix64 reference values shared with the SDK, Boltzmann weights, inverse CDF and frequencies, `analyze_move` (delta decomposition for both colours, personality restored, best move zero delta). Run by `tests/test_cpp_unit.py`, so CI runs them in every pytest job, also under ASan/UBSan. Mutations: TT replacement margin, `0-0` spelling, weight range, `sigma` of `delta_terms` (caught after adding the black-to-move case), JSON comma all fail; removing the zero-weight check of `sample_index` survives because it is equivalent for non-negative weights
- [~] Coverage: gcov/llvm-cov for the core and `pytest-cov` for the SDK and tools, reports as CI artifacts, thresholds fixed after the first measurement (never lowered without the user)
  - 2026-11-27: `pytest-cov` with subprocess measurement (`[tool.coverage.run] patch = ["subprocess"]`, so `regence-coach` and the tools started by tests count): **77.6 %** of SDK + tools on Windows (SDK modules 94-100 %; low: `tools/gui_games.py`, `fetch.py`, `proc.py`, `build.py`, which run on the work PC). Floor `fail_under = 75` until the first Linux number; CI Linux job runs `pytest --cov`, artifact `coverage-python`. Core: CMake option `REGENCE_COVERAGE` (`--coverage -fprofile-update=atomic`), gcovr 8.8; nightly job `Nightly coverage` (Linux) runs pytest against the instrumented engine, artifacts `nightly-coverage`. Locally on MinGW only single-process runs give valid counts (concurrent engine processes corrupt `.gcda` without file locks): `regence_unit` alone covers 58 % of core lines. **Open:** first Linux measurements (Python and core), then fix the core threshold (`--fail-under-line`) and raise the Python floor to the Linux number
- [~] Nightly mutation testing (mutmut for `regence_sdk`, mull or a scripted mutation set for the core) instead of manual mutation checks; surviving mutants reported as an issue
  - 2026-11-27: `tools.mutate` (list / check / run), a curated catalogue of 16 mutants (10 core, 6 SDK), each an exact replacement with the check that must fail (`regence_unit` and/or pytest files); restore of the exact bytes on every exit path; killed / survived / timeout; Markdown report; exit 0/1/2. mutmut does not run on Windows and mull needs Clang plugins MinGW lacks, so the set is scripted, as the item allowed. First full run locally: 15 of 16 killed in about 2 minutes; the survivor (`en-passant-check`, the rank test of `en_passant_consistent`) turned out equivalent at the pinned chess-library (its setFen already drops such a square), so it was replaced by `en-passant-origin`, which the new unit cases (origin and passed square occupied) kill. `tests/test_mutate.py` 7 tests (fast tier: a stale catalogue entry fails at once). Workflow `.github/workflows/nightly.yml` (daily 02:17 UTC + manual): build, `pytest -m nightly`, `tools.mutate run`, an issue listing survivors (one open issue, commented on later runs), report artifact; 30-minute fuzzing job. **Open:** the workflow has not run on GitHub yet (not pushed)
- [x] Property-based tests (Hypothesis): FEN round trip, PGN write→parse, softmax/sampler invariants (probabilities sum to 1, monotone in score, seed determinism)
  - 2026-11-27: `tests/test_properties.py`, 10 properties: `mirror_fen` involution; evaluation colour symmetry (total, total_stm, per-term cp) on random reachable positions (random playouts of up to 40 plies through the engine); UCI → SAN → UCI through `replay`; `write_pgn` → `parse_pgn` for single games and multi-game files (tags with quotes and backslashes, comments, NAGs, `0-0` spellings); probabilities sum to 1, cap masks, never favour a worse score; `sample_index` lands on a positive weight and is monotone in u; SplitMix64 determinism and range; engine `bot_sample` = SDK choices. Default profile derandomized (60 examples, 1.8 s), nightly profile 2,000 examples each (55 s, 10 passed). While writing the PGN property the parser bug with `0-0` was found and fixed (`3f85488`)
- [~] Test tiers as pytest markers: `fast` (< 30 s, pre-commit), default, `slow`, `nightly`; CI runs default on every push and `nightly` on a schedule
  - 2026-11-27: `fast` is set by `tests/conftest.py` for every test outside the engine fixtures' closure and not slow/nightly (372 tests, 11–15 s, no build needed) and runs as the pre-commit hook `pytest-fast`; `nightly` is deselected by `addopts` (`-m 'not nightly'`): `tests/test_nightly.py` (property suite with the nightly profile, exact `delta_trace` on all plies of the 4 test games at depth 10; 2 passed in 2 min locally); default tier 1008 passed in 83 s. `test_docs` now checks the jobs of every workflow file. **Open:** the scheduled run on GitHub (not pushed)
- [x] Request correlation: optional `"id"` in every JSON command, echoed in the response; the SDK checks it and raises on a mismatch (second line of defence after the desync fix)
  - 2026-11-28: ARCHITECTURE §6 first: prefix `id <n> <command>` (n in 0..2^53-1, exact in JSON), `"id":n` as the first member of every JSON reply of that command, `error` and the search thread's replies included (a thread-local id handed to the worker by `launch`); non-JSON lines unchanged; malformed prefixes answer `error {"command":"id"}` and run nothing. `protocol {"version":1,"minor":1}`: minor versions are new, 0.2.0 engines (no `minor`) get unnumbered requests. SDK: `_json_command` numbers requests (`requests_sent`), checks replies and errors, poisons the client and kills the engine on a mismatch (`EngineError`). `tests/test_request_ids.py` 27 tests (red first: 27 failed); `test_protocol_version` updated to the new reply. The fuzz harness tamed commands only by their first word, so `id 10 go …` ran an unlimited search (timeout after the new seed `request_ids.txt`): fixed, input kept as `regression_request_id_prefix_hides_go_from_the_harness.txt`; fuzz_uci 2 × 20k runs clean. Mutants `request-id-check`, `request-id-echo` killed. No search change
- [x] `EnginePool` in the SDK: N engine processes, health check (`isready` with timeout), restart of a poisoned engine, bounded queue with backpressure; tests with a deliberately hung engine
  - 2026-11-28: ARCHITECTURE §7 first; `regence_sdk/engine_pool.py`: `EnginePool(size, path=, max_waiting=4*size, health_timeout=5, hash_mb, command_timeout, book)`, `acquire()` / `run(job)`, lazy health check before lending (not `running` or no `readyok` within the timeout → `restart()`, counted in `restarts`), the client always returns to the pool, `EnginePoolFull` beyond `max_waiting`, cancelled waiters leave the queue, `close()`. `tests/test_engine_pool.py` 9 tests: 3 engines in parallel (peak 3 busy), a search beyond `command_timeout` (poisoned) and a **suspended** process (alive, silent: psutil) both replaced, killed-while-idle replaced, command error keeps the engine, backpressure, cancelled waiter, closed pool, start failure. The red phase was skipped (code first); compensated by mutants `pool-restart` (survived the first version of the tests, killed after adding the suspended-engine case) and `pool-backpressure` (killed, test bounded by a 5 s timeout)

**DoD:** `uci_ext.cpp` replaced by units each < 500 lines; C++ unit tests and coverage in CI; nightly mutation and property tests running; pool and request ids tested; bench unchanged.

---

## Milestone 15 — Measuring coaching quality

The coach is the product's main promise and today it is checked by 32 fixtures that break on every search change.

- [x] Golden set: about 500 positions with a played move and a known best move, from (a) the Lichess puzzle database (CC0, database.lichess.org; themes such as `fork`, `pin`, `skewer`, `hangingPiece`, `mateIn2`, `discoveredAttack`, `deflection`), (b) the existing coaching fixtures, (c) quiet positional mistakes from rated games; stored in `tests/data/` with its source and licence; built by a `tools/` script with a pinned file hash
  - 2026-11-24: `tests/data/coach_golden.json`, 507 positions, built by `tools.coachbench build` (ARCHITECTURE §11.1): 300 Lichess puzzles (12 themes × 25; the judged move is the player's move that allowed the tactic), 7 coach fixtures, 200 human moves from rated Lichess games (150 quiet positional inaccuracies/mistakes confirmed at depth 20 out of 554 depth-12 candidates among 16,000 sampled moves, and 50 good moves). Reference: depth 20, capped at 60 s per search (504 reached 20, 3 stopped at 18–19). SHA-256 pinned in `tests/test_coachbench.py`; sources CC0, noted in `THIRD_PARTY_NOTICES.md`
- [x] Metric **stability**: share of golden positions where the verdict class and the main cause (top `delta_trace` domain or motif) are identical at depths 8, 10, 12 and between two builds
  - 2026-11-24 on master: **58.6 %** (puzzles 76.3 %, games 31.0 %, fixtures 85.7 %); of the 210 unstable positions 158 change the verdict between depths 8, 10 and 12, the rest only the cause. Target ≥ 90 % not met
  - 2026-11-28 analysis: the instability is mostly shallow search, not interpreter noise. Of the 158 verdict changes 132 end at depth 12 on the depth-20 reference verdict (13 at depth 8); 131 of them move `delta_cp` by 25 cp or more between depths 8 and 12; 52 positions change only the cause (mostly material ↔ psqt). Agreement with the reference: depth 8 67.9 %, 10 77.9 %, 12 88.8 % (games 57.0 → 67.5 → 88.0 %); median `analyze_move` time 77 / 258 / 611 ms at depths 10 / 12 / 14. Decision on the default coach depth asked in TODOME 11 (proposal: 12)
- [x] Metric **faithfulness**: counterfactual check: removing the named domain from `delta_trace` must remove at least half of `delta_cp`; a cause that explains less is not stated as the main one
  - 2026-11-24 on master: **85.1 %** over 295 positions (puzzles 93.9 %, games 70.5 %). Target ≥ 80 % met overall; quiet positional moves stay below it. The interpreter does not yet suppress a main cause that explains less than half (next step, M16)
- [x] Metric **verdict agreement**: the verdict class (blunder/mistake/inaccuracy/good) against a deep reference search (depth 20+) on the same positions
  - 2026-11-24 on master: **77.9 %** (puzzles 84.3 %, games 67.5 %). Main disagreements (reference → depth 10): blunder → mistake 30, inaccuracy → good 27, mistake → inaccuracy 19, mistake → good 14, inaccuracy → mistake 14
- [x] `tools.coachbench`: prints `Explain: stability S %, faithfulness F %, agreement A %` like `bench`; a search or eval commit records it in its message next to `Bench:`; CI fails when a metric drops by more than its tolerance against `master`
  - 2026-11-24: `tools.coachbench run|compare|build`; one run takes 40 s on 4 engine processes (every analysis after `ucinewgame`, results independent of `--jobs`, tested). Baseline `tests/data/coachbench_baseline.json`, CI step `Coaching quality gate` in the Linux job (tolerance 2.0 points); `CLAUDE.md` §5 asks for `Explain:` under `Bench:`. `tests/test_coachbench.py` 19 tests; seven mutants of the metric, gate, sampling and fresh-game code all killed
- [ ] Replace the depth-sensitive fixtures with golden-set assertions "by motif" (closes the technical-debt item on coaching fixtures)
  - 2026-11-24 partly: the seven judged fixture positions are in the golden set and its gate, so a search change that moves their verdict shows up as a metric change with the position named. The text assertions of `test_coach_explanations.py` stay (they check the Russian and English phrases); they are replaced by golden-set assertions when M16 adds motif labels
- [ ] Decision for TODOME 7 (reasons for excellent moves) applied and covered by the golden set

**DoD:** the three metrics measured on master and recorded here; a CI gate on regressions; the old fixtures migrated; ARCHITECTURE section on coach metrics written first.

2026-11-24: `Explain: stability 58.6 %, faithfulness 85.1 %, agreement 77.9 % (507 positions)` on master (`f7c7905` search, bench 500,127); ARCHITECTURE §11 written first. Open: fixture text migration (with M16) and TODOME 7

---

## Milestone 16 — Tactical motifs and threats: from "what" to "why"

Pure analysis of the refutation line and the position; the evaluation and `EvalTrace` stay unchanged (invariant 4).

- [ ] Spec first (ARCHITECTURE §7): the motif list, the exact detection rule of each, the JSON field `motifs` of `analyze_move` (motif, squares, pieces, ply in the line), the SDK schema
- [ ] Motif detector on the refutation PV and on the played line: hanging piece, fork (incl. knight and pawn forks), pin (absolute/relative), skewer, discovered attack/check, double check, overloaded defender, deflection, removal of the defender, trapped piece, back-rank mate and smothered mate patterns, mate in N
- [ ] Threat analysis: the opponent's threat before the move (null-move search at reduced depth from the position before the played move); the coach says "you ignored the threat Nxf7" when the played move does not meet a threat the best move meets
- [ ] Missed opportunity: when the best move wins material or mates by a motif, the coach names it ("you missed the fork Nc7+")
- [ ] Coach texts for every motif in both languages (`coach_texts.py`), with squares and pieces; the motif comes first, the `delta_trace` domains follow as supporting detail
- [ ] Accuracy on the puzzle part of the golden set: recall and precision per motif against Lichess theme tags (targets in the north star); per-motif table recorded here
- [ ] Fuzz seed and tests for the new JSON field; the detector runs outside the hot search loop (allocations allowed only there)

**DoD:** motifs and threats in `analyze_move` and in the reports in both languages; recall/precision targets met on the puzzle set; M15 metrics not worse.

---

## Milestone 17 — A human sparring partner at every level

Today the bot chooses among the top moves of a full 2900-strength search: it "knows and picks worse". Humans
mostly "do not see". By Brier score the current formula cannot tell the bands above 1400 apart, and 18–25 % of
human moves are outside its candidate set.

- [ ] Rating scale anchored to humans: decision on the reference scale (FIDE, Lichess, Russian categories) and on live calibration (TODOME 9); spec in ARCHITECTURE §5 first
- [ ] Anchors below 2000 (TODOME 5): weak engines of known rating and/or node-limited Regence chained to them; the chain's error is reported, not hidden
- [ ] Limited perception: per level a node/depth budget plus deterministic seeded evaluation noise, so a weak bot misses tactics instead of choosing a known worse move; candidates come from this limited search, a wider candidate set (e.g. MultiPV 10 + all captures and checks) raises coverage
- [ ] Fitted move-choice model: multinomial logit over candidate features (score at shallow and deep depth, capture, check, retreat, long diagonal move, SEE, piece type, book frequency, move distance), coefficients per rating band fitted by maximum likelihood on Lichess moves (`tools.humanlike` data, larger sample: ≥ 100k positions per band); the coefficients stay readable ("players of your level often miss backward moves")
- [ ] The fitted model replaces the hand formula of §5.3 only if it wins in Brier/log-loss in every band on held-out data; the M11 temperature fit is the baseline it must beat
- [ ] Human time use for sparring: the bot spends time like a human of its level (faster in book and obvious recaptures, longer in critical positions), within the clock; no effect on analysis mode
- [ ] Calibration campaign 800–2800 (step 200) with the new model and the book, table with 95 % intervals in this file and `README.md`; the M11 DoD (±100 Elo per level) is checked on this table
- [ ] Optional, after user approval (TODOME 9): Lichess BOT accounts for a few levels to collect real human games and ratings; their rating is an independent check of the calibration, their games feed the model
- [ ] Personalities on top of the human model: `tal_attacker`, `petrosian_iron`, … keep their style at every level; the Tal vs Petrosian test passes at 1200, 1800 and 2400

**DoD:** levels 800–2800 within ±100 Elo; Brier and coverage targets of the north star met; style test green at three levels; spec updated with the fitted model.

---

## Milestone 18 — Coaching adapted to the player and a training loop

- [ ] Level-aware coaching: `CoachInterpreter(player_elo=…)` changes the classification thresholds, the number of causes and the vocabulary (beginner: "the piece hangs", club: "weak square d5", master: pawn-structure plans); golden-set tests per level
- [ ] "Typical at your level": with the M17 model and the book the coach states how often players of the user's band make the same move ("40 % of players at 1400 play Bxf7+ here") and what stronger players play instead
- [ ] Player profile over many games (SDK level, no stored database, consistent with "Not planned"): errors by motif, by `EvalTrace` domain, by game phase and by time used; `regence-coach profile games.pgn` prints the profile and the three main weaknesses
- [ ] Training set from the player's own mistakes: positions where the user erred, exported as a PGN/puzzle file "find the best move", with spaced-repetition order (due dates in the file, not a database)
- [ ] Import of a player's games from the public Lichess API by username (optional dependency, rate limits respected, no credentials stored); no personal data leaves the user's machine except that API request
- [ ] Sparring scenarios: start the bot from a chosen opening or a position from the training set at the user's level, with the human book and the human model

**DoD:** level-aware texts in both languages with tests per level; profile and training export on a set of real games; documentation in `docs/GUIDE.md`.

---

## Milestone 19 — Strength throughput and explainable evaluation terms (background track)

- [ ] Worker pool for campaigns: more than one machine (work PC + cloud spot instances or volunteers), jobs split into chunks across workers, results merged on `sprt-results`; the laptop rule stays (never run matches there)
- [ ] SPSA tuning of the hand-set search constants (RFP, futility, LMR base/divisor, SE margin and depth, NMP reduction, aspiration width), then a gainer SPRT; values recorded in the spec
- [ ] Larger Texel dataset: positions from the Lichess evaluation database (CC0) plus self-play, mixed WDL/eval labels, ≥ 5M positions; re-fit and SPRT
- [ ] New evaluation terms that the coach can explain (each with a coach phrase in both languages, symmetry tests and an SPRT): passed-pawn dynamics (king distance, free path, blockade, unstoppable pawn), endgame scaling (opposite-coloured bishops, insufficient material, drawish pawn counts), safe checks in king danger, pinned pieces, non-linear mobility; king-danger curve made tunable
- [ ] Ablation campaign of the search techniques (TODOME 6)
- [ ] Gauntlet anchor of another engine family at about 3100 CCRL Blitz (closes the technical-debt item on one anchor family)

**DoD:** each item merged only with its SPRT; no M15 metric regression from new evaluation terms.

---

## Not planned (decisions)

- **NNUE or any opaque evaluator** — pure HCE (user, 2026-11-20; `ARCHITECTURE.md` §3.4, M10).
- **A home-grown chess game database (ChessBase-style)** — user, 2026-11-20. Storing and searching games is solved by ordinary databases (SQLite/PostgreSQL with a position index), the value of commercial databases is their data, and open data exists (Lichess, CC0). What we need from such databases is covered elsewhere: Syzygy tables and PGN import/export in the SDK (M12), a human opening book (M11); storing users' games belongs to the application built on the SDK.
