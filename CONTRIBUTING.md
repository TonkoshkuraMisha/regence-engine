# Contributing

Everything binding is in [`CLAUDE.md`](CLAUDE.md) (toolchain, standards, workflow); the design is in
[`ARCHITECTURE.md`](ARCHITECTURE.md), open work in [`TODO.md`](TODO.md), usage in [`docs/GUIDE.md`](docs/GUIDE.md).
This page is the short version.

## Set up

```powershell
uv sync                                                   # Python 3.12 environment, only through uv
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++
cmake --build build                                       # the engine, build/bin/regence_engine
uv run pre-commit install                                 # format and whitespace checks before every commit
```

## Before you open a pull request

All of these pass with zero errors and zero warnings (CI runs them):

```powershell
cmake --build build
uv run pre-commit run --all-files   # ruff, clang-format, whitespace, line endings
uv run ruff check .
uv run mypy regence_sdk tests tools
uv run pytest -v
```

- Write the failing test first, then the code. No `TODO` comments, stubs or commented-out code in production files.
- Never weaken a test, threshold or lint rule to get green.
- A change that can alter search or evaluation needs a self-play SPRT (`uv run python -m tools.match sprt`,
  ARCHITECTURE §9) and its commit message ends with `Bench: <n>`.
- A change a user can see (option, command, tool, CI job, build flag) updates `docs/GUIDE.md` in the same commit,
  and `CHANGELOG.md` gets a line.
- Code from Stockfish or any other GPL project must not be copied, translated or paraphrased (MIT licence).
- One task per commit; the message says what changed and why.

## Reporting problems

Bugs and ideas: a GitHub issue with the version (`id name` line of `uci`), the commands that reproduce it and the
output. Security problems: see [`SECURITY.md`](SECURITY.md).
