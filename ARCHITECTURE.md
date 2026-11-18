# ARCHITECTURE.md — `regence-engine` Technical Specification

Status: **normative**. Code, tests and this document must agree. Change this document first when a contract changes.

---

## 1. Purpose

| Product problem | Mechanism |
|---|---|
| Black-box engines cannot say *why* a move is bad | Hand-crafted evaluation (HCE) whose score is **exactly** the sum of 8 named, per-colour, tapered terms (`EvalTrace`), compared along the best line and the played line (`delta_trace`). |
| Engine bots play like 15 grandmaster moves followed by a random queen blunder | Personality weights act **inside** search (they change what the bot *wants*), and a complexity-adjusted Boltzmann sampler over MultiPV candidates (it errs where humans err: in sharp positions and at lower Elo). |

## 2. System topology

```
┌──────────────────────────── Python 3.12 (regence_sdk/) ────────────────────────────┐
│                                                                                      │
│  coach_interpreter.py ──► classifies moves, ranks root causes, Russian explanations  │
│        │                                                                             │
│  bot_selector.py ───────► T(Elo, C), Boltzmann sampling, human time model            │
│        │                                                                             │
│  engine_client.py ──────► asyncio subprocess, Lock-serialised, timeouts, kill fallback│
│        │   schemas.py (Pydantic v2, frozen, extra="forbid") validates every reply    │
└────────┼─────────────────────────────────────────────────────────────────────────────┘
         │ stdin: one command per line            stdout: one reply per line (unitbuf)
         ▼                                        UCI text  |  <keyword> {single-line JSON}
┌──────────────────────────── C++20 (core/) — build/bin/regence_engine.exe ────────────┐
│ main.cpp ─► UciEngine (uci_ext) ─► worker std::thread ─► Searcher (search)           │
│                 │                                          │        │                │
│                 │                                     TT (tt.hpp)  Evaluator (HCE)   │
│                 │                                                   │                │
│                 └──────── Personality (personality.hpp) ───────────►│ EvalTrace      │
│                                                                                      │
│ chess.hpp (Disservin/chess-library, MIT): bitboards, legal movegen, Zobrist, FEN/SAN │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

**Module boundaries**

| Module | Owns | Must not |
|---|---|---|
| `core/` | Move generation (via chess.hpp), evaluation, search, protocol I/O | Contain any natural-language coaching text or randomness that the SDK cannot seed |
| `regence_sdk/engine_client.py` | Process lifecycle and the wire protocol | Contain chess logic |
| `regence_sdk/coach_interpreter.py` | Classification, root-cause ranking, Russian text | Search or evaluate by itself |
| `regence_sdk/bot_selector.py` | Temperature, sampling, think-time model | Modify engine evaluation except through `set_personality` |

**Threading model (engine):** the main thread reads stdin. Search-type commands (`go`, `analyse`, `analyze_move`) run on one worker `std::thread`; any other command (except `isready`, `stop`, `quit`, `uci`) first joins the worker. `stop` sets an atomic flag that the searcher polls every 1024 nodes. All output passes through one mutex-guarded `emit()` writing `line + '\n' + flush`.

## 3. Explainable tapered evaluation (`EvalTrace`)

### 3.1 Domains

Each domain *d* is accumulated separately for WHITE and BLACK as a pair `(mg, eg)` in centipawns, *before* personality weighting.

| # | Domain (`json key`) | Contents (per colour *c*) |
|---|---|---|
| 1 | `material` | Piece values MG {P 82, N 337, B 365, R 477, Q 1025}, EG {P 94, N 281, B 297, R 512, Q 936}; bishop pair (+30, +50). |
| 2 | `psqt` | PeSTO-style piece-square tables, MG and EG, mirrored for black (`sq ^ 56` for white with a8-first tables). |
| 3 | `pawn_structure` | Doubled (−10, −25) per extra pawn on a file; isolated (−10, −15); backward (−8, −10); connected (supported or phalanx) (5+2r, 3+2r); passed by relative rank r: MG {0,5,10,18,30,50,80}, EG {0,10,18,30,50,80,120}. |
| 4 | `mobility` | For N, B, R, Q: `(safe_squares − base) × weight`. Safe = attacked squares not occupied by own pieces and not attacked by enemy pawns. Base {N 4, B 6, R 7, Q 13}; weights MG {4,5,2,1}, EG {4,5,4,2}. |
| 5 | `king_safety` | Shelter (MG only): +12 per shield pawn within two ranks ahead on the king file ±1; −10 per missing shield pawn; −10 per own-semi-open file; −15 extra per fully open file. Danger: attack units *U* = Σ weight(pt) × \|attacks ∩ zone\| with weights {N 2, B 2, R 3, Q 5}; the zone is the king square, its attacks, and one rank further forward. Penalty = min(600, U²/4) if ≥ 2 attackers (or ≥ 1 with an enemy queen), else 2U; halved without an enemy queen; applied as (−p, −p/4). |
| 6 | `threats` | By *c* against enemy pieces: pawn attacks a piece (+45, +35); minor attacks R/Q (+30, +20); rook attacks Q (+30, +20); hanging piece, attacked and undefended (+40, +25); hanging pawn (+8, +12). |
| 7 | `space_and_outposts` | Safe central space (files c–f, own ranks 2–4, not attacked by enemy pawns, double-counted behind own pawns) × 2 MG; knight outpost (+30, +20) and bishop outpost (+18, +8) on relative ranks 4–6, pawn-supported, unattackable by enemy pawns; rook open file (+25, +10), semi-open (+12, +6), rook on 7th (+15, +25). |
| 8 | `tempo` | Side to move (+18, +10). |

The trace also exports integer **features** per colour (piece counts, passed/doubled/isolated/backward/connected pawns, mobility, king shield, open king files, king attackers and attack units, hanging and threatened pieces, outposts, rook files, space). The coach uses them to name root causes.

### 3.2 Game phase and tapering

$$P = \min\Big(24,\ \sum_{\text{pieces}} \phi(pt)\Big),\qquad \phi(N)=\phi(B)=1,\ \phi(R)=2,\ \phi(Q)=4,\ \phi(P)=\phi(K)=0$$

For a score $s = (s_{mg}, s_{eg})$:

$$\operatorname{taper}(s, P) = \left\lfloor \frac{s_{mg}\cdot P + s_{eg}\cdot(24-P)}{24} \right\rfloor_{\to 0}$$

Integer division truncates toward zero, so $\operatorname{taper}(-s) = -\operatorname{taper}(s)$.

### 3.3 Exact decomposition

With personality percentages $\pi_{d,c}$ (100 = neutral):

$$cp_d = \operatorname{taper}\big(\operatorname{scale}(T_{d,W}, \pi_{d,W}) - \operatorname{scale}(T_{d,B}, \pi_{d,B}),\ P\big),\qquad \text{Eval}_{white} = \sum_{d=1}^{8} cp_d$$

`total` is *defined* as the sum of the term contributions, so the decomposition is exact (no residual). `total_stm = ±total`.

### 3.4 Invariants (enforced by tests)

1. **Mirror symmetry:** $\text{Eval}_{white}(FEN) = -\text{Eval}_{white}(\text{mirror}(FEN))$, where `mirror` flips ranks, swaps colours and side to move, and mirrors castling and en-passant. It must also hold per term ($cp_d$) and per feature (swapped colours).
2. **Exactness:** `total == sum(terms[d].cp)`.
3. **Neutral objectivity:** `eval_json` and coaching always use the neutral personality.

## 4. Search architecture

| Component | Specification |
|---|---|
| Driver | Iterative deepening, depth 1 to 64. Depth 1 always completes (stop is ignored until then). |
| Root | Full-width root over legal moves (optionally restricted by `searchmoves`). Root moves are re-ordered each iteration: PV moves first, then by last score. |
| Aspiration windows | From depth ≥ 5 (and not after a mate score), window = prev ± 25 cp. On fail-low or fail-high the root search stops (beta cutoff at the root), δ doubles, and the failed bound moves to `score ∓ δ`; after 3 failures the window is full. Applied to MultiPV line 1; other lines use a full window. The re-search count is reported per `go`. |
| PVS | First move full window; later moves null window, then a re-search on `alpha < score < beta`. |
| Transposition table | 64-bit Zobrist keys from chess.hpp; entry {key, score (int16, mate scores ply-adjusted), move (uint16), depth (int8), bound, generation}. Index = `mulhi64(key, size)`. Replacement is depth-preferred with ageing: an entry from the current generation that is > 2 plies deeper is kept unless the new bound is EXACT. The TT is cleared when personality weights or (for asymmetric styles) the engine colour change. |
| Quiescence | Stand pat, captures (and all evasions when in check), SEE < 0 captures pruned, delta pruning (stand-pat + victim + 200 < α). TT probed at depth 0. PV collected so leaf traces are quiet. |
| SEE | Swap-list algorithm with x-ray re-discovery; the king may only recapture onto an undefended square. Values {P 100, N 320, B 330, R 500, Q 950, K 20000}. |
| Move ordering | TT move → good captures (SEE ≥ 0, MVV-LVA) → promotions → killer 1 → killer 2 → history → bad captures. |
| Pruning and reductions | Check extension. RFP: non-PV, not in check, depth ≤ 6, `eval − 80·depth ≥ β`. NMP: non-PV, depth ≥ 3, `eval ≥ β`, side has non-pawn material, R = 3 + depth/6. LMP: quiet moves at depth ≤ 3 after `4 + 2·depth²` moves. LMR: `R = ⌊0.75 + ln(d)·ln(m)/2.25⌋`, −1 at PV nodes, −1 for killers, only for quiet non-checking moves after 3 moves. Mate-distance pruning. |
| Draws | Repetition (1-fold within search), 50-move rule, insufficient material → `draw = −contempt` from the engine's perspective. |
| MultiPV | For k = 1..K, search the root excluding the moves of lines 1..k−1; lines are sorted by score. Each line keeps its full PV. |
| Time | `movetime` → hard deadline (`movetime − 5` ms). Clock → `base = usable/mtg + 0.75·inc` (mtg = 30 if unknown); soft = base, hard = min(usable/3, 3·base); a new iteration starts only if elapsed < 0.6·soft. Node limits are checked every 1024 nodes. |
| Memory | No heap allocation in `negamax`, `qsearch`, `evaluate`, `see` or ordering: `chess::Movelist` and fixed-size arrays. chess.hpp keeps the board history in a private `std::vector`, so at search start the engine makes and unmakes `MAX_PLY + 8` null moves, growing its capacity once. This is verified by `test_hot_loop_does_not_allocate` through the `allocs` counter (a replaced global `operator new`): a 10-ply search makes about 28 allocations per iteration, all root bookkeeping, and fewer than 0.002 per node. |

Mate scores: `MATE = 31000`, bound `MATE − 128`; `mate_in_moves(s) = (MATE − s + 1)/2` for s > 0.

## 5. Bot personality and cognitive softmax model

### 5.1 In-search weight vector

$$\mathbf{w} = (w_{mat}, w_{psqt}, w_{pawn}, w_{mob}, w_{ks\_own}, w_{ks\_enemy}, w_{threats}, w_{outposts}, w_{tempo}, \text{contempt})$$

All weights are integer percentages in [0, 400]; `contempt` is in centipawns, [−500, 500]. The engine colour *e* is the root side to move.

| Domain | Weight applied to colour *e* | Weight applied to the opponent |
|---|---|---|
| material, psqt, pawn_structure, mobility, space_and_outposts, tempo | $w_d$ | $w_d$ |
| king_safety | $w_{ks\_own}$ (own king danger; "caution") | $w_{ks\_enemy}$ (enemy king danger; "aggression") |
| threats | $w_{threats}\cdot w_{ks\_enemy}/100$ (own threats) | $w_{threats}\cdot w_{ks\_own}/100$ (enemy threats) |

The engine also keeps a base `king_safety` weight $w_{ks}$ (UCI `W_KingSafety`, default 100). The king-safety percentages above are multiplied by it: own $= w_{ks}\cdot w_{ks\_own}/100$, opponent $= w_{ks}\cdot w_{ks\_enemy}/100$. With the default $w_{ks}=100$ this is exactly the table. $w_{ks\_own}$ is the UCI option `Caution`; $w_{ks\_enemy}$ is `Aggression`. All products use integer arithmetic, truncating toward zero.

Because the weights act inside alpha-beta, a Tal profile (high $w_{ks\_enemy}$, low $w_{mat}$) genuinely *prefers* attacking lines and sacrifices, rather than merely picking them at random.

### 5.2 Position complexity $C \in [0, 1]$

Computed by the engine for the root and reported in `analysis`/`analyze_move`:

| Symbol | Definition |
|---|---|
| τ | min(1, (legal captures + legal checks) / 8) — tactical density |
| h | min(1, hanging pieces of both sides / 2) |
| κ | min(1, max(king attack units W, B) / 30) — king attack weight (`features[*].king_attack_units` of the neutral root trace) |
| χ | 1 if in check else 0 |
| g | min(1, max(0, E₁ − E₂) / 300) — MultiPV spread (an "only move" is hard) |
| b | min(1, legal moves / 40) — breadth |

$$C = \operatorname{clip}_{[0,1]}\big(0.25\,\tau + 0.20\,h + 0.15\,\kappa + 0.10\,\chi + 0.25\,g + 0.05\,b\big)$$

With fewer than two candidates (MultiPV 1, or a single legal move), g = 0. The engine's `complexity` JSON object is the same in `analysis` and `analyze_move`:
`{"legal_moves","captures","checks","in_check","hanging","king_attack_units","best_gap_cp"(int|null),"score"}`, where `captures`/`checks` count legal moves, `hanging` is the sum over both colours and `king_attack_units` is the maximum over both colours.

### 5.3 Temperature and sampling

$$T_{base}(\text{Elo}) = T_0 \cdot 2^{(2600-\text{Elo})/400},\qquad T(\text{Elo}, C) = T_{base}(\text{Elo})\cdot(1 + \alpha C),\quad \alpha = 1$$

Candidate scores $E_i$ are side-to-move centipawns normalised to [−2000, 2000] (mate in *m* → ±(2000 − m)). Candidates with $E_1 - E_i > \text{cap}(\text{Elo}, C)$, where

$$\text{cap} = \big(100 + 0.35\cdot\max(0, 2800-\text{Elo})\big)\cdot(0.5 + C),$$

get probability 0 (humans do not hang a queen in a quiet position). For the rest:

$$P(i) = \frac{\exp\big((E_i - E_1)/T\big)}{\sum_j \exp\big((E_j - E_1)/T\big)}$$

When $T \le 0.5$ the best move is played deterministically. The RNG is seedable (`BotSeed`, or the SDK's `seed`) for reproducible tests.

### 5.4 Human time model (SDK)

$t = t_{base}\cdot(0.6 + k_C\,C)\cdot f_{phase}\cdot \text{LogNormal}(0, \sigma)$, clamped to $[t_{min},\ \text{remaining}/20 + 0.8\,\text{inc}]$; with a single legal move, $t = t_{min}$. $f_{phase} = 0.5$ in the opening (fullmove < 10 and P ≥ 20), else 1.

Symbols map to `TimeModel`: $t_{base}$ = `base_seconds`, $k_C$ = `complexity_factor`, σ = `variance`, $t_{min}$ = `min_seconds`. P is the `phase` of the root trace; the fullmove number comes from the FEN. Without a clock (`remaining` unknown) only the lower clamp applies. If the upper bound is below $t_{min}$, $t = t_{min}$.

### 5.5 Sampling procedure (SDK, reproducible)

`BotSelector(profile, seed)` owns one `random.Random(seed)`. For each decision it draws, in this order: (1) `u = rng.random()`, then picks the first candidate whose cumulative probability exceeds `u` (candidates in engine order, best first; floating-point leftovers fall to the last candidate with P > 0); (2) the time noise `rng.lognormvariate(0, σ)`. With the same seed and the same analyses, a game is replayed exactly.

The bot searches with its own personality (`set_personality`, engine-side bot mode off) at `profile.depth` (or `profile.movetime_ms`) with MultiPV `profile.multipv`, so the candidate scores already reflect its style. The SDK then applies §5.2–5.4 with T₀ = `base_temperature` and C = the engine's `complexity.score`.

## 6. Wire protocol

Transport: UTF-8 lines over stdin/stdout. Every JSON reply is exactly one line: `<keyword> <compact-json>`. Errors: `error {"command": "<cmd>", "message": "<text>"}`, followed by nothing else for that command. (`setoption`/`position` errors are followed by the normal `readyok` when the client syncs with `isready`.)

### 6.1 Standard UCI (subset)

`uci`, `isready`, `ucinewgame`, `setoption name <N> value <V>`, `position (startpos|fen <FEN>) [moves <uci>...]`, `go [depth|movetime|nodes|wtime|btime|winc|binc|movestogo|multipv|mate N] [infinite] [searchmoves <uci>...]`, `stop`, `quit`. `info` lines: `info depth D seldepth S multipv K score (cp X|mate M) nodes N nps R hashfull H time T pv <moves>`.

Options: `Hash`, `Clear Hash`, `MultiPV`, `PersonalityName`, `W_Material`, `W_PSQT`, `W_PawnStructure`, `W_Mobility`, `W_KingSafety`, `W_Threats`, `W_Space`, `W_Tempo`, `Aggression`, `Caution`, `Contempt`, `BotMode`, `TargetElo`, `Temperature`, `BotMultiPV`, `BotSeed`.

### 6.2 Utility extensions

| Command | Reply |
|---|---|
| `perft <d>` | `perft {"depth":d,"nodes":n,"time_ms":t,"nps":r}` |
| `divide <d>` (alias: `go perft <d>`) | `divide {"depth":d,"nodes":n,"time_ms":t,"nps":r,"moves":{"e2e4":n,...}}` |
| `d` | `fen <FEN>` |
| `see <uci>` | `see {"move":uci,"value":cp}`: static exchange evaluation of a legal move (mover's gain) |
| `allocs` | `allocs {"count":n}`: global `operator new` calls since process start (diagnostic) |
| `bench [depth <d>]` | `bench {"depth":d,"positions":8,"nodes":n,"time_ms":t,"nps":r,"per_position":[n1,...,n8]}` |

`bench` searches 8 fixed positions (startpos, Kiwipete, the perft suite positions 3–6, a Greek-gift middlegame and a rook endgame) to depth *d* (default 10, range 1..20) with the neutral personality, MultiPV 1 and a cleared hash and history before **each** position, always on a 16 MB table (the user's Hash size is restored afterwards). Node counts therefore depend only on the code and *d*, not on earlier commands or the `Hash` size, and `nodes` is the engine's **signature**: any change to search or evaluation that alters it must be explained. The engine's personality is restored afterwards. `nps` = nodes × 1000 / max(1, time_ms). A `bench` interrupted by `stop` or `quit` answers `error {"command":"bench",...}` and never reports partial node counts as a signature (piped scripts should end at EOF, which lets it finish).

At the end of every `go`, before `bestmove`, the engine emits `info string search nodes <n> aspiration_researches <k>`.

### 6.3 `eval_json`

Input: `eval_json [weighted]`. It evaluates the current `position`.
- `eval_json`: objective, neutral personality. Used by coaching.
- `eval_json weighted`: the engine's current personality (`setoption`/`set_personality`), with the **side to move as the engine colour** *e* from §5.1. Raw per-colour `mg`/`eg` scores stay unweighted; only `cp` and `total` change.
- `trace` is a legacy alias that replies with the keyword `trace` and the same payload.
- Any other argument → `error {"command":"eval_json",...}`.

Output: `eval_json <EvalTrace>`:

```json
{"fen":"<FEN>","side_to_move":"white|black","phase":0..24,"total":int,"total_stm":int,
 "terms":{"material":{"white":{"mg":int,"eg":int},"black":{"mg":int,"eg":int},"cp":int},
          "psqt":{...},"pawn_structure":{...},"mobility":{...},"king_safety":{...},
          "threats":{...},"space_and_outposts":{...},"tempo":{...}},
 "features":{"white":{"pawns":int,"knights":int,"bishops":int,"rooks":int,"queens":int,
                      "bishop_pair":int,"passed_pawns":int,"doubled_pawns":int,"isolated_pawns":int,
                      "backward_pawns":int,"connected_pawns":int,"mobility":int,"king_shield":int,
                      "king_open_files":int,"king_attackers":int,"king_attack_units":int,
                      "hanging_pieces":int,"threatened_pieces":int,"outposts":int,"rook_open_files":int,
                      "rook_semiopen_files":int,"rooks_on_seventh":int,"space":int},
             "black":{...same keys...}}}
```

Invariant: `total == Σ terms[*].cp`. `cp` is white-POV.

### 6.4 `analyze_move`

Input: `analyze_move move <uci> [depth <d>] [multipv <k>] [movetime <ms>]`. Parameters may appear in any order. `depth` defaults to 10 (range 1..64) and `multipv` to 1 (clamped to 1..64, then to the number of legal moves). `movetime` replaces the default depth unless `depth` is also given. It uses the current `position` and always the **neutral** personality; the engine's personality is restored afterwards.

Errors (`error {"command":"analyze_move",...}`): a missing or illegal `move`, an unknown parameter, a missing or non-integer value, or a root with no legal moves.

Algorithm:
1. MultiPV-*k* search of the root.
2. If the played move is not line 1, a forced-move (`searchmoves`) search of the played move with the same limits; its PV is the refutation line. If that search scores the played move strictly above line 1, the played move becomes `best` and `is_best` is true.
3. Each PV (best and played) is played out, then extended by a full-window quiescence search (captures, promotions and check evasions) to a **quiet leaf**, which is traced with the neutral evaluator. The leaf FEN is the trace's `fen`. The candidates' `pv` arrays stay as reported by the search; the extension appears only in the leaf.

Output: `analyze_move <json>`:

```json
{"fen":"<FEN>","side_to_move":"white|black","move":uci,"depth":int,"multipv":int,"legal_moves":int,
 "nodes":int,"time_ms":int,"is_best":bool,"delta_cp":int,
 "best":   {Candidate},
 "played": {Candidate},
 "candidates":[{Candidate}, ...],
 "complexity":{Complexity, §5.2},
 "root_trace":{EvalTrace},
 "best_leaf_trace":{EvalTrace},
 "played_leaf_trace":{EvalTrace},
 "delta_trace":{"perspective":"white|black","total":int,
                "terms":{"material":int,"psqt":int,"pawn_structure":int,"mobility":int,
                         "king_safety":int,"threats":int,"space_and_outposts":int,"tempo":int}}}
```

`Candidate = {"move":uci,"san":SAN,"score_cp":int,"mate":int|null,"normalized_cp":int,"depth":int,"pv":[uci...],"pv_san":[SAN...]}` (side-to-move POV; a mate maps to `score_cp = ±(10000 − m)`).

`delta_trace.terms[d] = σ·(played_leaf_trace.terms[d].cp − best_leaf_trace.terms[d].cp)`, with σ = +1 if the mover is white, −1 if black (mover POV: negative means the played move is worse in that domain). `delta_trace.total = Σ_d delta_trace.terms[d] = σ·(played_leaf_trace.total − best_leaf_trace.total)`. `delta_cp = max(0, normalized(best) − normalized(played))`.

`depth` is the deepest completed iteration of the MultiPV search; `multipv` is the effective number of lines (= `len(candidates)`); `nodes` and `time_ms` cover both searches; `best` equals `candidates[0]` unless step 2 promoted the played move. The reply is emitted as soon as the searches finish (no buffering); traces and JSON formatting take well under 50 ms.

`explain <uci> [depth N] [movetime MS]` is kept unchanged as the legacy precursor (keyword `explain`, fields `best`/`user`); new code uses `analyze_move`.

### 6.5 `set_personality`

Input: `set_personality json <compact_json>`:

```json
{"name":"tal_attacker",
 "weights":{"material":85,"psqt":100,"pawn_structure":70,"mobility":140,
            "threats":150,"space_and_outposts":110,"tempo":120},
 "ks_own":60,"ks_enemy":170,"contempt":25,
 "bot":{"enabled":false,"target_elo":2600,"temperature":18,"multipv":6,"seed":0}}
```

Omitted keys keep their current value; unknown keys produce an `error`. The change takes effect for the next search (hot-swap, TT cleared). Output: `personality <json>` echoing the full effective personality in the same schema.

Rules:
- `weights` accepts all eight term names, including `king_safety` (the base $w_{ks}$ of §5.1). `ks_own` is `Caution` and `ks_enemy` is `Aggression`; `set_personality` and `setoption` edit the same state.
- Value types and ranges: `name` is a non-empty string of at most 64 printable ASCII characters without spaces. Each weight, `ks_own` and `ks_enemy` is an integer in [0, 400]; `contempt` is in [−500, 500]. Under `bot`: `enabled` is a boolean, `target_elo` an integer in [400, 3200], `temperature` in [0, 1000], `multipv` in [1, 32], and `seed` in [0, 2147483647]. Numbers must be integers (`100.0` and `1e2` are rejected).
- Validation is **atomic**: any error (malformed JSON, unknown or duplicate key, wrong type, out-of-range value, trailing characters) produces `error {"command":"set_personality","message":...}` and changes nothing. Messages from the JSON parser include the byte offset.
- `set_personality json {}` is a valid no-op that echoes the current personality. A changed `bot.seed` reseeds the sampler.
- The echo always contains every key: `name`, `weights` (all 8 terms), `ks_own`, `ks_enemy`, `contempt`, and `bot` with all 5 fields.

The JSON parser (`core/include/json.hpp`) is a small recursive-descent reader written for this project (MIT, no dependencies). It handles objects, arrays, strings (with `\uXXXX` escapes and surrogate pairs, encoded to UTF-8), numbers, `true`/`false`/`null`, a nesting limit of 32 and rejection of duplicate keys. It runs only when a command arrives, never in the search.

### 6.6 Implementation status (known deviations from this spec)

The code in `core/` predates this spec and is tracked as unverified in `TODO.md`. Known gaps, each with a `TODO.md` task:

- ~~`analyze_move` / `set_personality`~~: done in M4. `explain` is kept as a legacy command (§6.4).
- ~~`trace` / term key `space`~~: done in M2 (`eval_json`, `space_and_outposts`; `trace` kept as an alias).
- ~~Complexity κ and weights~~: done in M4 (§5.2).
- ~~Aspiration windows / board-history reservation~~: done in M3.

## 7. Python SDK contracts

- `EngineClient`: `start/quit/__aenter__/__aexit__`, `is_ready`, `new_game`, `set_option(s)`, `set_position`, `go`, `go_infinite` + `stop`, `eval_json`, `analyze_move`, `set_personality`, `perft`. One `asyncio.Lock`; a timeout on every read; `kill()` on shutdown failure.
- `CoachInterpreter.interpret(raw: AnalyzeMoveResult) → MoveExplanation`: classification from expected-score loss $\Delta W = W(E_{best}) - W(E_{played})$ (clamped at 0, $E$ = `normalized_cp`) with $W(cp) = 50 + 50\,(2/(1+e^{-0.00368208\,cp}) - 1)$.
  - Bands (percentage points): **best** if `is_best` or `delta_cp == 0`; else **excellent** ΔW < 2; **good** 2 ≤ ΔW < 10; **inaccuracy** 10 ≤ ΔW < 20; **mistake** 20 ≤ ΔW < 30; **blunder** ΔW ≥ 30. (The earlier draft's "good < 5" left 5–10 unassigned; it is folded into *good*.)
  - Mate overrides, applied first: the played move allows a forced mate against the mover (`played.mate < 0`) while the best move does not ⇒ **blunder**. The best move mates (`best.mate > 0`) and the played move does not ⇒ **blunder** if `played.normalized_cp < 300`, else **mistake** (a missed mate in a won position).
  - Centipawn floor: `delta_cp ≥ 200` ⇒ at least **mistake**.
  - Root causes (`insights`): the `delta_trace` terms with a loss of at least 15 cp (tempo excluded), most negative first, at most 3, each explained in Russian from leaf feature differences (pieces lost or not won, hanging/threatened pieces, pawn-shield and open files, king attack units, isolated/doubled/backward/passed pawns, mobility, outposts, open files, space). Mate insights come first.
  - The motif is **tactical** when a mate is involved, or when material + threats account for ≥ 50 % of the summed losses (negative delta_trace terms, tempo excluded: the leaf tempo flips with the parity of the PV length); **positional** otherwise; **none** for the best move.
  - `summary` is one or two Russian sentences: the classification, the loss in pawns versus the best move, and the main root cause.
- `BotSelector.decide(analysis) → BotDecision`: implements §5.2–5.4 exactly. Presets live in `regence_sdk/personalities/*.json`, validated by `BotProfile`.

## 8. Verification matrix

| Property | Test file |
|---|---|
| perft (startpos d1–5, Kiwipete, EP/castling/promotion positions) | `test_engine_uci.py` |
| UCI handshake, `go` limits, `stop`, MultiPV distinct and sorted, mates found | `test_engine_uci.py` |
| Mirror symmetry (50 FENs), exact decomposition, feature detection | `test_eval_trace.py` |
| SEE, mates, WAC tactics, MultiPV, TT reuse, allocation discipline | `test_search.py` |
| `analyze_move` schema and `delta_trace` exactness, complexity formula, `set_personality` validation and hot-swap, reply latency | `test_uci_extensions.py` |
| Classification on real FENs, tactical vs positional motif, Russian summaries | `test_coach_explanations.py` |
| Softmax maths, Elo/complexity monotonicity, Tal vs Petrosian divergence (seeded) | `test_bot_personalities.py` |
| `bench` determinism and signature; 8 concurrent clients × 50 mixed commands; 10,000-search soak with RSS sampling | `test_stress.py` |

**Soak protocol** (`test_stress.py`): one engine with `Hash` = 1 MB (so the table is fully touched during warm-up and cannot mask a leak), a mixed command cycle (`go depth/nodes`, `analyse`, `analyze_move`, `eval_json`, `set_personality`, `position … moves`, `see`), **10,000 searches** in total. RSS (resident set / Windows working set, via `psutil`) is sampled every 500 searches; the baseline is the maximum of the samples taken during the first 2,000 searches (warm-up), and every later sample must be ≤ 1.05 × baseline. The engine's `allocs` count is reported alongside.

**Aggression metric** (Tal vs Petrosian test): pressure that a chosen move *m* puts on the opponent, $A(m) = U_{opp} + 10\cdot(\text{threatened}_{opp} + \text{hanging}_{opp}) + 40\cdot[m \text{ gives check}]$, read from the opponent's features in the neutral `eval_json` of the position after *m* (`king_attack_units`, `threatened_pieces`, `hanging_pieces`). Captures earn nothing: winning material is not aggression. The test requires Tal's mean to be higher **and** Tal to be ahead in more positions than behind, so a single position cannot decide it.
