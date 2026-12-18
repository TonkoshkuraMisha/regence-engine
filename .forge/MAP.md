mode: mapped

# FORGE MAP — regence-engine

Last updated: 2026-12-18. FORGE reads and writes **only** where this map points; it keeps no copies in `.forge/`.

## Where things live

| FORGE concept | Where in the project | How to write |
|---|---|---|
| Project description | `CLAUDE.md` §1–4, §6; `ARCHITECTURE.md` (the spec); `README.md` | Never duplicated; update the original |
| Session log ("where we stopped") | `TODO.md`: first open `[ ]` tasks and their dated evidence lines; the latest "Передача …" section of `TODOME.md` | Dated sub-bullet `  - YYYY-MM-DD: …` under the task, English |
| Done archive | `TODO.md` (`[x]` with evidence), `CHANGELOG.md`, git history | |
| Decision register | `TODOME.md` (owner questions and decisions, numbered §N, Ukrainian); "decided (user)" lines in `TODO.md`; `TODO.md` → "Not planned (decisions)" | New question/decision = next `## N.` in `TODOME.md`, with options, a recommendation and what is done meanwhile |
| ADR | None numbered. Contracts live in `ARCHITECTURE.md` (update it **first**, `CLAUDE.md` §5.1); decision context in `TODOME.md` §N | A one-way decision = a `TODOME.md` section plus the spec change |
| Lessons (`/forge learn`) | `CLAUDE.md` §7 "Mistakes agents already made"; process risks in `TODO.md` → "Technical debt and risks"; guard tests in `tests/` | Rule text needs the owner's consent (file of the owner's process) |
| Task plan M+ | The task in `TODO.md`; campaign drafts in `tools/campaigns/drafts/`; longer plans in `.forge/work/<date>-<slug>/` | |
| Quality standard | `CLAUDE.md` §3–5 (gates, TDD, `Bench:`/`Explain:` lines, SPRT); `.github/workflows/ci.yml`; `tools.localci` | The stricter rule wins over FORGE gates |
| End-of-session protocol (`/forge save`) | `CLAUDE.md` §5 steps 4–5 (gates, tick `TODO.md` with evidence); a "Передача" section in `TODOME.md` when work moves to the other machine; push once per session | |
| Release process (mode ship) | `docs/GUIDE.md` §9, `tools.release`, CI job "Release (tag v*)" | Tag only after CI is green on the release commit |
| Strength and quality measurement | `docs/GUIDE.md` §6, `tools.match` / `tools.campaign` (results on branch `sprt-results`), `docs/MEASUREMENTS.md` (generated) | Strength only by games (SPRT, gauntlet) |
| Technical debt | `TODO.md` → "Technical debt and risks" | |
| Metrics | `bench` signature; `tests/data/coachbench_baseline.json`; `tests/data/motifbench_baseline.json`; README rating | |

## Project rules that override FORGE

- Language: talk to the owner in their language (Ukrainian); repository files in English; `TODOME.md` in Ukrainian;
  **no Russian anywhere** (`tests/test_language_policy.py`).
- Files the agent does not restructure without permission: `CLAUDE.md`, `TODOME.md`, `ARCHITECTURE.md` contracts,
  `.github/workflows/*`.
- Commit only when the owner asks; one task per commit; `Bench:` line on every search or evaluation change.
- The repository is **public** (since 2026-12-18): no hosts, machine paths, account names, keys or personal data here.
- Two machines push to `master` (laptop and the match PC): `git fetch origin` first (`CLAUDE.md` §7).
- Matches never run on the laptop (`TODO.md` → technical debt).

## Preparing a new clone or worktree

- Engine: `cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=g++` and `cmake --build build`
  (most tests need it); `uv sync`.
- `.cache/` (fastchess, anchors, Syzygy tables, Lichess downloads) is filled by the tools on demand.
