# CLAUDE.md — Agent Constitution for `regence-engine`

This file governs **all** AI-agent and human work in this repository. It is binding.
When it conflicts with a task prompt, stop and ask the user before deviating.

`regence-engine` is a hybrid **C++20 compute core** (`core/`) plus a **Python 3.12 async SDK** (`regence_sdk/`) for:

1. **Explainable coaching**: every static evaluation decomposes exactly into an `EvalTrace` of 8 positional domains. Move quality is explained via `delta_trace = played_leaf_trace − best_leaf_trace`.
2. **Human-like stylized bots**: personality weight vectors applied *inside* search, plus complexity-adjusted Boltzmann (softmax) sampling over MultiPV candidates.

Read **`ARCHITECTURE.md`** (the spec) and **`TODO.md`** (the roadmap) before starting any task.

---

## 1. Environment (native Windows)

| Item | Value |
|---|---|
| OS / shell | Windows 11, PowerShell 7.x (Git Bash also available) |
| Python | 3.12 in `.venv`, managed **only** by `uv` |
| C++ compiler | MinGW-w64 GCC 16.2.0 (`g++`, UCRT, POSIX threads) |
| Build | CMake 4.4.4 + Ninja 1.13.2 |
| VCS | git, working branch `master` |

If `g++`, `cmake` or `ninja` are not on `PATH` in a fresh shell (WinGet installs update the *user* PATH only for new sessions), prepend them for the current PowerShell session:

```powershell
$W = "$env:LOCALAPPDATA\Microsoft\WinGet\Packages"
$env:PATH = "$W\BrechtSanders.WinLibs.POSIX.UCRT_Microsoft.Winget.Source_8wekyb3d8bbwe\mingw64\bin;" +
            "$W\Ninja-build.Ninja_Microsoft.Winget.Source_8wekyb3d8bbwe;C:\Program Files\CMake\bin;$env:PATH"
```

## 2. Exact toolchain commands

Run everything from the repository root.

```powershell
# C++ — configure (always explicit: Ninja + g++ + Release)
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++
# C++ — build
cmake --build build
# Binary (unified output dir for every generator/config)
.\build\bin\regence_engine.exe

# Python — dependencies (never pip, never edit [project.dependencies] by hand)
uv add <pkg>
uv add --dev <pkg>
uv sync

# Quality gates
uv run ruff check .            # lint   (use --fix while iterating)
uv run ruff format --check .   # format (use `uv run ruff format .` to apply)
uv run mypy regence_sdk tests tools  # strict type check
uv run pytest -v               # tests (needs the compiled engine)
uv run pre-commit run --all-files   # ruff, clang-format 23.1.5, whitespace, LF (`uv run pre-commit install` once)
```

Useful engine one-liners (piped stdin; EOF waits for finite searches to finish):

```powershell
"position startpos`nperft 5" | .\build\bin\regence_engine.exe
"position startpos`ngo depth 12" | .\build\bin\regence_engine.exe
```

Static analysis and fuzzing (run before committing C++ changes; CI runs the same plus ASan/UBSan):

```powershell
# clang-tidy, pinned (warnings are errors; checks and exclusions in .clang-tidy)
uvx --from clang-tidy==23.1.4 clang-tidy -p build --extra-arg=--target=x86_64-w64-windows-gnu core/src/*.cpp
# Fuzz targets (fuzz/) in a separate build dir: MinGW uses the standalone driver with _GLIBCXX_ASSERTIONS
cmake -B build-fuzz -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++ -DREGENCE_FUZZ=ON
cmake --build build-fuzz
.\build-fuzz\bin\fuzz_json.exe -runs=2000000 -seed=1 fuzz\corpus\json
.\build-fuzz\bin\fuzz_uci.exe -runs=20000 -seed=1 fuzz\corpus\uci   # writes crash-input / timeout-input on failure
.\build-fuzz\bin\fuzz_book.exe -runs=500000 -seed=1 fuzz\corpus\book
```

Every input that ever crashed or hung a fuzz target stays in `fuzz/corpus/` as `regression_*`, so every run replays it.

Do **not** run `uv init` (already initialised). Do not commit `build/`, `build-*/`, `.venv/` or `.idea/`.

## 3. C++20 standards (`core/`)

### Build
- `CMAKE_CXX_STANDARD 20`, extensions **off**.
- Warnings: `-Wall -Wextra -Wpedantic` (GCC/Clang), `/W4` (MSVC). **The build must stay warning-free.** `chess.hpp` is included as a `SYSTEM` header, so its warnings are not ours.
- Release optimisation via generator expressions only: GCC/Clang `-O3 -march=native -funroll-loops`; MSVC `/O2 /Ob2 /Oi /Ot /arch:AVX2`. Never hard-code GCC flags unconditionally.
- **Distributed binaries are built with `-DREGENCE_PORTABLE=ON`**, which replaces `-march=native` with `-march=x86-64-v3` (AVX2). CI always uses it, so release artifacts run on any x86-64 CPU from about 2015 on. A native build on a developer machine may contain AVX-512 instructions and must never be distributed. Search results do not depend on this option (same `bench` signature). On Linux it also embeds libstdc++/libgcc (`-static-libstdc++ -static-libgcc`); the CI Linux job builds inside the `manylinux_2_28` container (glibc 2.28) and fails if the binary needs anything beyond `libc`/`libm`/`ld-linux` or a glibc symbol newer than 2.28.
- Output directory is forced to `${CMAKE_BINARY_DIR}/bin` for **all** configurations (`CMAKE_RUNTIME_OUTPUT_DIRECTORY[_<CONFIG>]`).
- The core sources form the static library `regence_core`, linked by the engine and by the fuzz targets. `-DREGENCE_SANITIZE=address,undefined` instruments everything that links it (CI only; never for release binaries).
- **Static linking on MinGW is mandatory**: `target_link_options(regence_engine PRIVATE -static)`, so `libstdc++`, `libgcc` and `libwinpthread` are embedded. Verify with `objdump -p build\bin\regence_engine.exe | Select-String "DLL Name"`: only `KERNEL32.dll` and `api-ms-win-crt-*` may appear.

### Windows pipe safety (non-negotiable)
- `main()` executes `std::cout << std::unitbuf;` before any output.
- Every protocol line is emitted through **one** mutex-guarded function that writes `line << '\n' << std::flush`. Never write to `std::cout` from anywhere else; never use `std::endl` ad hoc; never write partial lines.
- Every request produces a deterministic terminal line (`uciok`, `readyok`, `bestmove …`, `<keyword> {json}`, or `error {json}`) so the Python reader can never block forever.
- JSON responses are **single-line**, compact and UTF-8, prefixed by their keyword (see `ARCHITECTURE.md` §6).

### Performance and memory
- **Zero heap allocation inside the hot search loop** (`negamax`, `qsearch`, `evaluate`, `see`, move ordering): use `chess::Movelist` (fixed-capacity stack array), fixed-size stack arrays and `constexpr` tables. `std::vector`, `std::string`, `new` and `malloc` are allowed only at the root, at search start-up, and in I/O formatting.
- Lookup tables are `constexpr` or built once at static-initialisation time.
- Evaluation must be colour-symmetric by construction (relative ranks, mirrored tables, truncation-symmetric tapering).

### Licensing
- All code must be MIT-compatible. Move generation, Zobrist keys, FEN/SAN come from **`Disservin/chess-library`** (`chess.hpp`, MIT), fetched by CMake `FetchContent` and pinned to an exact commit SHA.
- **Never** copy, translate or paraphrase code from Stockfish or any other GPL project. Public-domain ideas (PVS, LMR, SEE, PeSTO-style tables, etc.) are fine when written from scratch.

### Style
- Namespace `regence`. Headers in `core/include/`, sources in `core/src/`. `#pragma once`.
- `[[nodiscard]]` on pure queries; `constexpr`/`const` wherever possible; no raw owning pointers.
- 4-space indent, 120 columns, LF line endings (see `.editorconfig`).

## 4. Python 3.12 standards (`regence_sdk/`, `tests/`)

- **100% type annotations, `mypy --strict` clean** (configured in `pyproject.toml`, with the pydantic plugin). No `# type: ignore` without a justifying comment.
- **Pydantic v2** for every IPC schema and coaching/bot model, with `ConfigDict(frozen=True, extra="forbid")`. The engine's JSON must validate *exactly*; an unknown field is a protocol bug.
- **Async-first subprocess management**: `asyncio.create_subprocess_exec` with piped stdin/stdout, `stderr=DEVNULL`, a large stream `limit`, `CREATE_NO_WINDOW` on Windows, an explicit timeout on every read, one `asyncio.Lock` serialising commands, a clean `stop`/`quit` shutdown, and a `kill()` fallback.
- Errors are typed: `EngineError`, `EngineCommandError` and `EngineNotFoundError`. Never swallow exceptions silently.
- Ruff rules: `E, W, F, I, B, UP, SIM, RUF, ASYNC, PT`; line length 120; double quotes; LF.
- Tests use `pytest` + `pytest-asyncio` (`asyncio_mode = "auto"`). Engine-backed tests use the `engine` fixture from `tests/conftest.py`. Statistical tests must use fixed RNG seeds and be deterministic.
- User-facing coaching text is produced in **English** by default; Ukrainian is available (`language="uk"`).
  Every phrase lives in `regence_sdk/coach_texts.py` and is added in both languages at once. **No Russian anywhere**
  in the repository (owner decision 2026-11-30; `tests/test_language_policy.py`).

## 5. Mandatory agent workflow (TDD + self-verification loop)

For **every** task:

1. **Read** `TODO.md` and `ARCHITECTURE.md`. Identify the milestone and the exact task. If the task changes a contract (protocol, schema, formula), update `ARCHITECTURE.md` **first**.
2. **Write or update failing tests** in `tests/` that encode the task's Definition of Done. Run them and confirm they fail for the right reason.
3. **Implement completely.** Forbidden in production code: `TODO`/`FIXME` comments, `pass` stubs, `NotImplementedError` placeholders, mock or hard-coded return values, and commented-out code.
4. **Verify**, in this order, with zero errors and zero warnings:
   ```powershell
   cmake --build build
   uv run ruff check --fix .
   uv run ruff format .
   uv run mypy regence_sdk tests tools
   uv run pytest -v
   ```
5. **Only then** mark the task `[x]` in `TODO.md`, appending verification evidence (test counts, perft node counts and timings, nps, etc.). Never tick a box on faith.

Additional rules:
- Never weaken a test, threshold or lint rule to get green. Fix the code, or escalate to the user.
- Keep commits scoped to one task. Commit only when the user asks.
- **Playing strength is judged only by games** (ARCHITECTURE §9). A commit that changes search or evaluation ends its message with `Bench: <n>` (the `bench` node count of that commit); `tools/build.py` refuses to build a ref whose bench differs. Such a change is accepted only with an SPRT result from `uv run python -m tools.match sprt`, recorded in `TODO.md`.
- **Coaching quality is judged by the golden set** (ARCHITECTURE §11). The same commit re-measures it
  (`uv run python -m tools.coachbench run --write-baseline tests/data/coachbench_baseline.json`), commits the baseline
  and adds `Explain: stability S %, faithfulness F %, agreement A % (N positions)` under `Bench:`; CI fails when a
  metric drops more than 2 points below the committed baseline.
- Report outcomes faithfully: if a gate fails, say so and show the output.
- **`docs/GUIDE.md` is the user guide (in English since 2026-11-29) and must describe `master`.** Any change a user can see (options, commands, tools, CI jobs, build flags, release or deployment steps) updates it in the same commit. `tests/test_docs.py` fails when an engine option, `tools.match` subcommand, pytest marker, test file, CMake option or CI job is missing from it.

## 6. Repository map

```
CMakeLists.txt            C++20 build (FetchContent chess-library, static MinGW, bin/ output)
pyproject.toml            uv project, ruff/mypy/pytest config
core/include/             eval_trace.hpp eval_params.hpp evaluator.hpp personality.hpp tt.hpp search.hpp uci_ext.hpp book.hpp
                          bot_sampler.hpp analysis.hpp (analyses as structs) motifs.hpp (M16 tactical motifs) uci_parse.hpp (input parsing)
                          personality_json.hpp json.hpp (reader) json_writer.hpp (typed writer) diagnostics.hpp
core/src/                 evaluator.cpp eval_params_default.inc (generated) search.cpp main.cpp json.cpp json_writer.cpp
                          diagnostics.cpp book.cpp analysis.cpp motifs.cpp uci_parse.cpp personality_json.cpp
                          UciEngine by command group: uci_ext.cpp (loop, dispatch, go) uci_options.cpp (uci, setoption) uci_position.cpp
                          uci_analysis.cpp uci_bot.cpp uci_tools.cpp
regence_sdk/              schemas.py engine_client.py engine_pool.py coach_interpreter.py coach_texts.py bot_selector.py fen.py pgn.py
                          report.py cli.py profile.py (M18 player profile) training.py (M18 exercises, spaced repetition)
                          lichess.py (M18 games of a player from the public Lichess API) sparring.py (M18 a game
                          against a bot of the player's level, then a review)
                          personalities/*.json, books/human.rgbook (human opening book, when built)
tests/                    conftest.py test_smoke.py test_engine_uci.py test_eval_trace.py test_search.py
                          test_uci_extensions.py test_coach_explanations.py test_bot_personalities.py test_stress.py
                          test_match_tools.py test_uci_compliance.py test_docs.py test_campaign.py
                          test_pgn.py test_dataset.py test_eval_params.py test_tune.py test_search_features.py test_report.py test_cli.py
                          test_book.py test_humanlike.py test_cpp_selftest.py test_release.py test_coachbench.py
                          test_cpp_unit.py test_properties.py (Hypothesis) test_mutate.py test_nightly.py (-m nightly)
                          test_request_ids.py test_engine_pool.py test_protocol_version.py test_wheel.py test_motifs.py test_motifbench.py
                          test_coach_tactics.py test_coach_fixtures.py test_coach_levels.py test_coach_typical.py
                          test_sparring.py test_profile.py test_training.py test_lichess.py test_localci.py
                          (+ cpp/: evaluator_instances.cpp = regence_selftest, unit_*.cpp = regence_unit (doctest);
                          raw_engine.py: line-level engine access for protocol tests)
                          (+ data/fastchess_games.pgn)
tools/                    strength measurement: sprt.py pgn.py pins.py fetch.py build.py match.py campaign.py; release.py (tag-driven release);
                          coachbench.py (M15 coach metrics; golden set tests/data/coach_golden.json, baseline coachbench_baseline.json)
                          motifbench.py (M16 motif recall/precision vs Lichess themes; tests/data/motif_puzzles.json, motifbench_baseline.json)
                          dataset.py tune.py (M10 tuning positions, Texel tuner); book.py humanlike.py (M11 human opening book, human-likeness)
                          (campaigns/*.json, syzygy_345.json; downloads in .cache/);
                          gui_games.py (GUI-style referee for pondering and clock tests); mutate.py (mutation testing);
                          localci.py (the CI gates on this machine, no Actions minutes; --linux: Linux jobs in Docker,
                          localci_linux.sh)
fuzz/                     fuzz_json.cpp fuzz_uci.cpp fuzz_book.cpp (libFuzzer entry points), standalone_main.cpp,
                          corpus/{json,uci,book}
.clang-tidy               static-analysis checks (pinned clang-tidy 23.1.4)
.clang-format .pre-commit-config.yaml   C++ style and the pre-commit hooks (CI job Pre-commit); .github/dependabot.yml
CONTRIBUTING.md SECURITY.md  contributor rules in short, vulnerability reporting
docs/GUIDE.md             user guide (English): how it works, build, use, test, measure, release, deploy
LICENSE, THIRD_PARTY_NOTICES.md   MIT licence; chess-library notice and GCC runtime notes (shipped in the wheel)
.github/workflows/ci.yml  Windows (MSYS2 UCRT64 GCC) + Linux CI running all gates; ASan/UBSan, libFuzzer, clang-tidy
.github/workflows/nightly.yml  weekly (Sundays): pytest -m nightly, tools.mutate (issue on survivors), 30-min fuzzing
```

## 7. Mistakes agents already made (do not repeat)

- **Start from `git fetch origin` and compare `master` with `origin/master`.** The owner works on two machines (a laptop
  and the work PC that plays the matches), and both push to `master`. On 2026-12-18 a release commit was prepared on a
  clone three commits behind; the push was rejected and the rebase hit a conflict in `docs/GUIDE.md`.
- **Check a fact about the repository before stating it.** Merged or not, bench, version: `git log --grep '^Bench:' -1`,
  `git branch -r --merged master`, `cat VERSION`. On 2026-12-18 an agent called the M11 campaign draft stale ("bench
  changed by Texel") from memory; Texel was never merged and the bench was unchanged (`tools.campaign prepare` checks
  the bench of every draft anyway).
- **Before a long match campaign, run each job's options once (`go`) and check the behaviour it measures.** For a
  bot: a non-zero `temperature` in `info string bot`. On 2026-12-18 an agent queued the M11 calibration (6,000 games,
  6 h) with `Temperature` at its default 0, so every `TargetElo` played the best move and measured about 2790.
  `tools.campaign prepare` now refuses such a bot job (ARCHITECTURE §9.6).
