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
│  coach_interpreter.py ──► classifies moves, ranks root causes, explains (ru, en)    │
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
| `regence_sdk/coach_interpreter.py` | Classification, root-cause ranking, English or Ukrainian text | Search or evaluate by itself |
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
4. **The explained evaluation is the playing evaluation.** The engine plays with this hand-crafted evaluation and nothing else: no neural network (NNUE) or other opaque evaluator chooses moves (decision of 2026-11-20, `TODO.md` M10). Strength comes from search and from tuning these parameters, which must keep invariants 1–2.

## 4. Search architecture

| Component | Specification |
|---|---|
| Driver | Iterative deepening, depth 1 to 64. Depth 1 always completes (stop is ignored until then). |
| Root | Full-width root over legal moves (optionally restricted by `searchmoves`). Root moves are re-ordered each iteration: PV moves first, then by last score. |
| Aspiration windows | From depth ≥ 5 (and not after a mate score), window = prev ± 25 cp. On fail-low or fail-high the root search stops (beta cutoff at the root), δ doubles, and the failed bound moves to `score ∓ δ`; after 3 failures the window is full. Applied to MultiPV line 1; other lines use a full window. The re-search count is reported per `go`. |
| PVS | First move full window; later moves null window, then a re-search on `alpha < score < beta`. |
| Transposition table | 64-bit Zobrist keys from chess.hpp; entry {key, score (int16, mate scores ply-adjusted), move (uint16), depth (int8), bound, generation}, stored as two relaxed-atomic 64-bit words {key ⊕ data, data} so that threads share it without locks: a probe whose words no longer combine to its key (a torn concurrent store) is a miss. Index = `mulhi64(key, size)`. Replacement is depth-preferred with ageing: an entry from the current generation that is > 2 plies deeper is kept unless the new bound is EXACT. The TT (with the histories) is cleared when a field that changes search scores changes (term weights, aggression, caution, contempt) or, for asymmetric styles, the engine colour changes; setting an equal personality, a new name or new bot-sampling fields keeps it, so the neutral swap of coaching commands is free for a neutral engine. An engine with a style that changes scores keeps a second table and second histories for the neutral searches of `analyze_move` and `explain` (the *analysis context*, allocated at the first such command with the size of `Hash`, so memory doubles from then on): the coaching command swaps its contents with the engine's table (which the Lazy SMP helpers share) instead of clearing, so analyses reuse their own table and the engine's play keeps its own. `ucinewgame`, `Hash` and new evaluation parameters drop the analysis context. Results then depend on the earlier commands of the process; the same command sequence gives the same results. |
| Lazy SMP | `go` with `Threads` = n starts n − 1 helper searchers that share only the transposition table (each keeps its own histories, killers, pawn cache and correction history). The main searcher clears and ages the table before the helpers start; helpers search the same root (same `searchmoves`, depth limit, tablebase probing and tablebase root ranking, MultiPV 1, no clock or node limit) and are stopped and joined when the main search ends, on every exit path. Only the main searcher's iterations are reported and its best move is played; reported nodes are the main searcher's. `bench`, `analyse`, `analyze_move`, `explain` and `eval_json` always search with one thread, so their output does not depend on `Threads`. |
| Pawn cache | The pawn-structure term depends only on the two pawn bitboards, so the search's evaluations read it from a per-searcher cache: 16,384 entries of {white pawns, black pawns, raw per-colour score}, index = top 14 bits of `white·0x9E3779B97F4A7C15 ⊕ black·0xC2B2AE3D27D4EB4F`, used only when both bitboards match (no collisions), always replaced. The value is unweighted, so it does not depend on the personality and is never cleared. Traced evaluations (`eval_json`, coaching) always compute the term and its feature counts. Search results are identical with or without the cache (same `bench`). |
| Quiescence | Stand pat, captures (and all evasions when in check), SEE < 0 captures pruned, delta pruning (stand-pat + victim + 200 < α). TT probed at depth 0. PV collected so leaf traces are quiet. |
| SEE | Swap-list algorithm with x-ray re-discovery; the king may only recapture onto an undefended square. Values {P 100, N 320, B 330, R 500, Q 950, K 20000}. |
| Move ordering | TT move → good captures (SEE ≥ 0; `16·value(victim) + capture history / 8`) → promotions → killer 1 → killer 2 → counter-move → quiets by `history + cont₁ + cont₂` → bad captures (same key). |
| Histories | All per searcher, cleared with the TT, `int16` range `±16384` kept by the gravity update `h ← h + b − h·|b|/16384`. **Butterfly** `[side][from][to]` (halved at every `go`). **Continuation** `[piece, to of the move 1 ply back][piece][to]` (cont₁) and the same table for the move 2 plies back (cont₂); a null move has no entry. **Capture history** `[moving piece][to][captured type]`. **Counter-move** `[piece][to of the previous move]` → the quiet move that refuted it. Bonus `b = min(16·d² + 32·d + 16, 1200)`. On a β-cutoff by a quiet move: +b to its butterfly, cont₁, cont₂, killer and counter-move; −b to those of the quiets tried before it; −b to the capture history of the captures tried before it. On a β-cutoff by a capture: +b to its capture history, −b to the captures tried before it. |
| Correction history | Per side to move and pawn structure: 2 × 16,384 `int16` entries, index = top 14 bits of the pawn-cache mix, values in 1/256 cp clamped to ±64 cp, cleared with the histories. At every negamax node not in check, the **pruning eval** = raw static eval + entry/256 (clamped inside the mate bounds); it feeds *improving*, RFP (and its return value), NMP and futility pruning. Quiescence stand-pat stays the raw evaluation, so PV leaf scores are still exactly the `EvalTrace` totals. Update after the node's TT store, when not in check, the best move is quiet (or none), the score is not a mate score, and the bound is informative (not a lower bound ≤ eval, not an upper bound ≥ eval): `c ← (c·(256 − w) + clamp(256·(score − raw), ±64·256)·w)/256`, w = min(depth + 1, 16). |
| Singular extensions | At a non-root node with depth ≥ 8 whose TT entry has a move, depth ≥ depth − 3, a lower or exact bound and a non-mate score t: the node is searched again with the TT move excluded, null window at β_s = t − 2·depth, depth (depth − 1)/2, no TT cutoff, no RFP/NMP and no TT or correction-history store. If it fails low (< β_s) the TT move is extended by 1, or by 2 at non-PV nodes when the result is below β_s − 20 and the line from the root has fewer than 6 double extensions. Otherwise, at a non-PV node with β_s ≥ β the node returns β_s (multi-cut); else, when t ≥ β, the TT move is reduced by 1 (negative extension). |
| Pruning and reductions | Check extension. IIR: depth ≥ 4 (after the check extension) and no TT move → depth − 1. **Improving**: not in check and the (corrected) static eval exceeds the one 2 plies back (4 plies back when that node was in check; true when neither exists, e.g. near the root). RFP: non-PV, not in check, depth ≤ 6, `eval − 80·(depth − improving) ≥ β`. NMP: non-PV, depth ≥ 3, `eval ≥ β`, side has non-pawn material, R = 3 + depth/6. Move-loop pruning, only after the first move was searched and while the best score is above a mated score: LMP of quiet moves (non-PV, not in check) at depth ≤ 3 after `4 + 2·depth²` moves when improving, `2 + depth²` otherwise; futility pruning of quiet non-checking moves (non-PV, not in check) at depth ≤ 6 when `eval + 120 + 100·depth ≤ α`; SEE pruning at depth ≤ 8 of quiet moves with `SEE < −30·depth²` and of losing captures with `SEE < −100·depth`. LMR: `R = ⌊0.75 + ln(d)·ln(m)/2.25⌋`, −1 at PV nodes, −1 for killers, +1 when not improving, `−(history + cont₁ + cont₂)/8192` (rounded toward zero), only for quiet non-checking moves after 3 moves, then clamped to `[0, depth − 2]`. Mate-distance pruning. |
| Tablebases (Syzygy) | Probed through **Fathom** (MIT, pinned commit `c9c6fef`, compiled as C into the static library `fathom`) when `SyzygyPath` names directories with Syzygy files. Probe cardinality N = min(`SyzygyProbeLimit`, largest table found); N = 0 disables everything. **Scores:** `TB_WIN = MATE_BOUND − 1`; a tablebase win found at ply p scores `TB_WIN − p`, a loss `−TB_WIN + p`. The band `[TB_WIN − MAX_PLY, TB_WIN]` lies below the mate band, so `is_mate_score` stays false for it; the TT stores it ply-adjusted like a mate score (`|s| ≥ TB_WIN − MAX_PLY`). Wherever a mate score disables a heuristic (RFP β, NMP return, singular extensions, correction history, time-management drop) a tablebase score does too. **In search** (negamax below the root, not in a singular verification search): a node with ≤ N pieces, no castling rights and a 50-move counter of 0 is probed with WDL. Win → `TB_WIN − ply` (lower bound), loss → `−TB_WIN + ply` (upper bound), draw, cursed win and blessed loss → the draw score (exact): the 50-move rule counts. If the bound settles the window (exact, lower ≥ β, upper ≤ α) the node returns it after a TT store at depth min(depth + 6, 63) without a move. Otherwise, at a PV node, a win raises α and floors the result (stored as a lower bound when no move beats it) and a loss caps the result. Each successful probe counts one `tbhit`. Quiescence never probes. **At the root** (only `go`): when the root has ≤ N pieces and no castling rights, every root move is ranked with DTZ (Fathom `tb_probe_root_dtz`, 50-move rule on, `hasRepeated` = the root position occurred before), or with WDL when a DTZ table is missing. Rank 1000 = a win that the 50-move rule cannot spoil, 0 = draw, −1000 = a loss that cannot be saved; cursed wins and blessed losses lie in between. Among the root moves allowed by `searchmoves`, only those with the best rank are searched. When DTZ ranked the root, in-search probing is off for that search: every remaining move keeps the result and the evaluation drives towards mate. The reported score of a root line that is not a mate score is its tablebase value: `TB_WIN − 1` for a win, 0 for a draw (cursed and blessed included), `−TB_WIN + 1` for a loss. `analyse` and `analyze_move` probe in search but never rank or filter the root; `bench` never probes, so its signature does not depend on `SyzygyPath`. Fathom maps a table file on its first probe (its own `malloc`, outside the search's `operator new` discipline). |
| Feature switches | UCI option `SearchFeatures` (string, default `all`) turns single techniques off for tests and ablation SPRTs: `rfp`, `nmp`, `iir`, `se` (singular extensions with multi-cut and negative extension), `lmp`, `futility`, `see_pruning` (move-loop SEE pruning; quiescence keeps its own), `lmr`, `correction` (correction history: nothing is learnt, so the pruning eval stays the raw eval), `aspiration`. Value: comma-separated tokens applied left to right, `all`/`none` set every switch, `-x` turns x off, `x` or `+x` on; e.g. `all,-nmp,-se`. An unknown token is an `error` and changes nothing; a valid value is echoed as `info string SearchFeatures: <enabled switches or none>` and clears the TT and the histories (correction history included), so nothing learnt with other switches carries over. `bench` always runs with every switch on (restored afterwards), so the signature never depends on the option. Bench with `all` equals the bench without the option. |
| Draws | Repetition (1-fold within search), 50-move rule, insufficient material → `draw = −contempt` from the engine's perspective. |
| MultiPV | For k = 1..K, search the root excluding the moves of lines 1..k−1; lines are sorted by score. Each line keeps its full PV. |
| Time | `movetime` → hard deadline (`movetime − 5 − Move Overhead` ms). Clock → `usable = time − min(50, time/10) − Move Overhead`, `base = usable/mtg + 0.75·inc` (mtg = 30 if unknown); soft = base, hard = min(usable/3, 3·base). On the clock, a forced move (one legal root move) is played after depth 1; otherwise a new iteration starts only if elapsed < 0.6·soft·scale, where scale = (1.50 − 0.13·s)·d: s = number of consecutive iterations (max 5) that kept the best move, d = clamp(1 + 2/3·(previous score − score)/100, 0.9, 1.6) for the score change since the previous iteration (1 when either score is a mate score or at depth 1). `movetime` and depth/node limits are unaffected. Node limits are checked every 1024 nodes. |
| Memory | No heap allocation in `negamax`, `qsearch`, `evaluate`, `see` or ordering: `chess::Movelist` and fixed-size arrays. chess.hpp keeps the board history in a private `std::vector`, so at search start the engine makes and unmakes `MAX_PLY + 8` null moves, growing its capacity once. This is verified by `test_hot_loop_does_not_allocate` through the `allocs` counter (a replaced global `operator new`): a 12-ply Kiwipete search makes about 29 allocations per iteration, all root bookkeeping, and fewer than 0.002 per node. |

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

When $T \le 0.5$ the best move is played deterministically. The engine's default is $T_0 = 10$ cp (option `Temperature`, `bot.temperature` of §6.5; the SDK's `base_temperature` default is the same), so a GUI that sets only `UCI_LimitStrength` and `UCI_Elo` gets a weaker bot at a lower rating; $T_0 = 0$ disables sampling at every rating. The RNG is seedable (`BotSeed`, or the SDK's `seed`) for reproducible tests; the engine and the SDK draw with the same portable sampler (§5.5), so the same seed and the same candidates give the same move on every platform.

### 5.4 Human time model (SDK)

$t = t_{base}\cdot(0.6 + k_C\,C)\cdot f_{phase}\cdot \text{LogNormal}(0, \sigma)$, clamped to $[t_{min},\ \text{remaining}/20 + 0.8\,\text{inc}]$; with a single legal move, $t = t_{min}$. $f_{phase} = 0.5$ in the opening (fullmove < 10 and P ≥ 20), else 1.

Symbols map to `TimeModel`: $t_{base}$ = `base_seconds`, $k_C$ = `complexity_factor`, σ = `variance`, $t_{min}$ = `min_seconds`. P is the `phase` of the root trace; the fullmove number comes from the FEN. Without a clock (`remaining` unknown) only the lower clamp applies. If the upper bound is below $t_{min}$, $t = t_{min}$.

### 5.5 Sampling procedure (SDK, reproducible)

**Portable sampler (engine and SDK, one algorithm).** No standard-library distribution is used: `std::discrete_distribution` and `std::uniform_real_distribution` are implementation-defined and differ between libstdc++, libc++ and MSVC.

- Stream: **SplitMix64** (public domain; Steele, Lea, Flood 2014), state = seed as an unsigned 64-bit integer; each step adds `0x9E3779B97F4A7C15` to the state and returns `z ^ (z >> 31)` after `z = (z ^ (z >> 30)) · 0xBF58476D1CE4E5B9`, `z = (z ^ (z >> 27)) · 0x94D049BB133111EB` (mod 2⁶⁴). Known answer: seed 0 gives `0xE220A8397B1DCDAF`, `0x6E789E6AA1B965F4`, `0x06C45D188009454F`.
- Uniform draw: `u = (x >> 11) · 2⁻⁵³` ∈ [0, 1).
- Weights: a book move weighs its count; a search candidate weighs `exp((E_i − E_1)/T)`, or 0 when masked by the cap (§5.3); with `T ≤ 0.5` the first best candidate weighs 1 and all others 0. Candidates in engine order (best first), book moves in `book` order (§6.2).
- Choice: `total` = the weights summed left to right in double precision; the result is the first index *i* with `w_i > 0` and `u · total < w_0 + … + w_i` (same left-to-right sums); floating-point leftovers fall to the last index with a positive weight.
- One draw per decision, also when there is a single candidate or `T ≤ 0.5`: the engine draws once per bot `go` (book or search), the SDK once per `decide`/`decide_book`, so a bot game consumes the same stream on both sides. Seed 0 in the engine (`BotSeed`) and `seed=None` in the SDK mean a non-reproducible seed from the operating system.
- Exactness: `exp` and `pow` come from the platform's C library; a last-bit difference could change a choice only when `u · total` falls within about 10⁻¹⁶ of a boundary. The parity test (`test_bot_personalities.py`) compares weights and choices of the engine (`bot_sample`, §6.2) and the SDK on 1,000 random cases.

`BotSelector(profile, seed)` owns this stream for the move choice and a separate `random.Random(seed)` for the time noise `rng.lognormvariate(0, σ)` (§5.4). With the same seed and the same analyses, a game is replayed exactly.

The bot searches with its own personality (`set_personality`, engine-side bot mode off) at `profile.depth` (or `profile.movetime_ms`) with MultiPV `profile.multipv`, so the candidate scores already reflect its style. The SDK then applies §5.2–5.4 with T₀ = `base_temperature` and C = the engine's `complexity.score`.

### 5.6 Human opening book (M11)

Bots open like people of their level instead of like an engine. A **book** maps positions to the moves human players
of each rating band chose there, with how often they chose them. It is built offline by `tools/book.py` from rated
games of the Lichess open database (CC0, database.lichess.org) and read by the engine (`BookFile`, §6.1), so the same
book serves engine-side bots (fastchess gauntlets, GUIs) and SDK bots.

**Building** (`uv run python -m tools.book build SOURCE... -o FILE`). A source is a PGN file (`.pgn`, `.pgn.gz`,
`.pgn.zst`) or an `http(s)` URL of one, read as a stream (a URL is downloaded only as far as `--max-games` needs).
A game is used when it is standard chess from the initial position (no `FEN` tag, `Variant` absent or `Standard`),
both `WhiteElo` and `BlackElo` are integers, and its `TimeControl` `base+inc` has an estimated duration
`base + 40·inc ≥ --min-seconds` (default 180: blitz and slower; bullet and `-` are skipped). Its first `--max-ply`
moves (default 16) are replayed through the engine's `replay` command (an illegal move drops the game). Every ply
counts one occurrence of (position before the move, move, band of the **mover's** rating). Bands are given by their
lower bounds (`--bands`, default `1000,1400,1800,2200`): band *i* covers [lo_i, lo_{i+1}), the last one is open, and
a rating below lo_0 falls into band 0. While reading, entries seen exactly once are dropped every `--prune-every`
games (default 200 000) to bound memory; a move that occurs less often than that is lost, which only matters below
the final threshold. At the end a move is kept when its count in its band is at least `--min-count` (default 5).

**Position key**: FNV-1a 64 (offset basis 0xcbf29ce484222325, prime 0x100000001b3) over the UTF-8 bytes of the first
four FEN fields (placement, side, castling, en passant) joined by single spaces, as the engine writes the FEN
(`d`, `replay`). **Move code** (16 bits): from-square | to-square << 6 | promotion << 12, squares a1 = 0 … h8 = 63,
promotion 0 none, 1 n, 2 b, 3 r, 4 q; castling is the king's move in standard notation (`e1g1`).

**File format** (little-endian):

| Field | Size |
|---|---|
| magic `RGNBOOK1` | 8 bytes |
| band count *B* (1–16) | u32 |
| lower bound of each band, strictly increasing | *B* × i32 |
| max ply used when building | u32 |
| entry count *N* | u64 |
| entries, sorted by (key, band, move), no duplicates | *N* × 16 bytes: u64 key, u16 move, u8 band, u8 0, u32 count ≥ 1 |

The file size must be exactly 24 + 4·*B* + 16·*N* bytes; anything else (bad magic, band count, unsorted bounds or
entries, band ≥ *B*, zero count) is rejected when the file is loaded.

**Use.** The band of a rating is chosen like the band of a mover above. A book move for a position is drawn with
probability proportional to its count in that band, among the book moves that are legal there (a move that is not
legal, possible only after a key collision, is ignored). There is no other threshold at play time: the position is
"in book" as long as its band has any move. The engine plays from the book only in bot mode (`BotMode` or
`UCI_LimitStrength`), with a book loaded, for a `go` that is neither `infinite` nor `ponder`, and only when
`searchmoves` is absent: it draws the move with the bot's RNG (`BotSeed`), answers
`info string book move <uci> count <c> of <total> band <lo>` and `bestmove <uci>` without searching. The SDK's
`BotSelector.choose_move` does the same through the `book` command (§7). Book moves are the human part of the
opening; which Lichess band corresponds to which `TargetElo` is part of the calibration (M11): until then the band
is picked by `TargetElo` directly.

### 5.7 Human-likeness of the bot model (M11)

How often a bot would play the move a human of a given rating actually played (`tools/humanlike.py`).

**Positions** (`uv run python -m tools.humanlike sample SOURCE... -o FILE`): games accepted like the book's (§5.6:
rated standard games from the initial position, `base + 40·inc ≥ --min-seconds`) are replayed by the engine up to
`--max-ply` plies (default 80). From each game at most `--per-game` plies (default 2) are drawn with a seeded RNG
(`--seed`, default 1) among plies `--min-ply` (default 16, the end of the book) … `--max-ply − 1`; a drawn ply is
kept while the band of its mover (bands as in §5.6, `--bands`) has fewer than `--per-band` positions (default 300).
Reading stops when every band is full or the sources end. Each position is one JSON line
`{"fen": <position before the move>, "move": <the human move, UCI>, "rating": <the mover's rating>}`.

**Measure** (`uv run python -m tools.humanlike measure FILE [--elos 800,1200,1600,2000,2400,2800] [--depth 8]
[--multipv 6] [--temperature 10]`): every position is analysed once with the neutral personality (`analyse`, MultiPV
*K*, depth *d*); positions with one legal move are skipped. For a target rating *E* the bot's probability of each
candidate is the sampling distribution of §5.3 with T₀ = `--temperature` and C = the position's complexity; a move
outside the candidates has probability 0. Per band:

| Metric | Definition |
|---|---|
| `positions` | positions measured |
| `engine` | share of positions where the human move is the engine's best move (a plain engine of depth *d*) |
| `coverage` | share where the human move is among the *K* candidates: the ceiling of any bot built on them |
| `bot[E]` | mean over positions of the bot's probability of the human move: its expected move-matching rate |
| `brier[E]` | mean Brier score of the bot's distribution: Σᵢ pᵢ² − 2·p(human move) + 1 over the legal moves (0 best, 2 worst) |
| `best_elo` | the *E* with the lowest `brier[E]` (ties: the lower *E*) |

`bot[E] ≤ coverage` always; with T₀ = 0 every `bot[E]` equals `engine` and every `brier[E]` equals 2 − 2·`engine`.
The matching rate alone always favours the coldest bot (putting all weight on the likeliest move maximises it), so
`best_elo` uses the Brier score, a proper scoring rule: it is lowest for the distribution that spreads its choice
the way the humans do. The table is printed and written as JSON
(`-o`). It measures likeness of single moves, not strength: a bot can match humans of a band and still be stronger
or weaker than them, which only games tell (calibration gauntlets).

## 6. Wire protocol

Transport: UTF-8 lines over stdin/stdout. Every JSON reply is exactly one line: `<keyword> <compact-json>`. Errors: `error {"command": "<cmd>", "message": "<text>"}`, followed by nothing else for that command. (`setoption`/`position` errors are followed by the normal `readyok` when the client syncs with `isready`.)

**Request ids (protocol 1.1).** Any command may be prefixed with `id <n>`, where *n* is an integer in
0..2⁵³−1 (exact in every JSON reader): `id 17 analyze_move move e2e4 depth 10`. The engine runs the command as if the
prefix were absent, and every JSON reply line that command produces, `error` included and also those written later
by the search thread (`analysis`, `analyze_move`, `explain`, `bench`), gets `"id":n` as its **first** member:
`analyze_move {"id":17,"fen":...}`. Lines that are not JSON (`readyok`, `bestmove`, `info`, `fen`) are unchanged. A
malformed prefix (`id` alone, *n* not an integer in range, a second `id` prefix) is answered with
`error {"command":"id","message":...}` without an id and runs nothing; `id <n>` with no command after it answers
`error {"id":n,"command":"id","message":"missing command"}`. The SDK numbers its JSON requests when the engine
reports minor version ≥ 1 and checks that every reply and error carries its request's id; a reply with another id
means the pipe is out of step, so the client is poisoned and the engine killed (the first line of defence is the
timeout and cancel handling of `EngineClient`). Clients that never send the prefix see no difference.

### 6.1 Standard UCI (subset)

`uci`, `isready`, `ucinewgame`, `setoption name <N> value <V>`, `position (startpos|fen <FEN>) [moves <uci>...]`, `go [depth|movetime|nodes|wtime|btime|winc|binc|movestogo|multipv|mate N] [infinite] [ponder] [searchmoves <uci>...]`, `ponderhit`, `stop`, `quit`. `info` lines: `info depth D seldepth S multipv K score (cp X|mate M) nodes N nps R hashfull H [tbhits B] time T pv <moves>`; `tbhits` appears only while tablebases are loaded. A tablebase score (§4) is shown as `cp ±(9000 − d)`, d = plies between the score and `TB_WIN` (a root win reads `cp 8999`): above every evaluation, below every mate (JSON maps mate in m to ±(10000 − m)). JSON `score_cp` uses the same mapping; `normalized_cp` clamps it to ±1900 like any large score.

**Input validation.** `go`: a numeric keyword (`depth`, `movetime`, `nodes`, `wtime`, `btime`, `winc`, `binc`, `movestogo`, `multipv`, `mate`) must be followed by an integer, otherwise the reply is `error` and nothing is searched; unknown words are skipped one at a time. `position fen`: the placement must have exactly 8 ranks of 8 squares; there must be one king per side, the side that just moved must not be in check (so kings never touch), and no pawn may stand on the first or last rank; every castling right needs its king on the back rank and an own rook on the right's file (standard chess: king on e1/e8, rooks on a/h). An en passant square must be on the sixth rank from the mover's side, empty, with an enemy pawn in front of it (the pawn that just moved two squares) and an empty square behind it (where that pawn came from); chess-library otherwise generates a capture that removes the wrong piece (an assertion found by fuzzing). Move text must match `[a-h][1-8][a-h][1-8][qrbn]?` before it is looked up. The board is left unchanged on any error. These rules close inputs that chess-library accepts silently and that crashed or hung the engine under fuzzing (§8).

**Pondering.** `go ponder …` searches the expected position with no time limit; `bestmove` is held until `ponderhit` or `stop`. On `ponderhit` the clock budget of that `go` command starts counting from the moment of `ponderhit` (the time spent pondering was the opponent's), and a search that already ended (depth limit, forced mate) answers at once. `stop` during ponder answers at once. `ponderhit` with no ponder search running is answered with `info string` and otherwise ignored.

**Standard options:** `Ponder` (check; announces support, configures nothing), `Move Overhead` (spin 0–5000 ms, default 10; subtracted from every time budget: `movetime − 5 − overhead`, `usable = time − reserve − overhead`), `Threads` (spin 1–64, default 1, values outside clamped silently; Lazy SMP for `go` only, see §4), `UCI_LimitStrength` (check; the same switch as `BotMode`), `UCI_Elo` (spin 400–3200; the same value as `TargetElo`), `UCI_Chess960` (check), `SyzygyPath` (string, default `<empty>`; one or more directories separated by `;` on Windows and `:` elsewhere; `<empty>` or an empty value unloads the tables; answered by `info string Syzygy tablebases: largest N pieces`, N = 0 when nothing was found), `SyzygyProbeLimit` (spin 0–7, default 7; the largest piece count probed, 0 = off). Check options accept only `true`/`false`; anything else is an `error`.

**Chess960.** With `UCI_Chess960` on, FENs may use Shredder/X-FEN castling letters (`HFhf`), castling moves are read and written as king-takes-rook (`e1h1`), and every move in protocol output (`bestmove`, `pv`, JSON replies) uses that notation. With it off, a FEN whose castling field is not made of `KQkq-` is rejected (`invalid FEN: … need UCI_Chess960`), and castling is written `e1g1`.

Engine-specific options: `Hash`, `Clear Hash`, `MultiPV`, `SearchFeatures` (§4), `PersonalityName`, `W_Material`, `W_PSQT`, `W_PawnStructure`, `W_Mobility`, `W_KingSafety`, `W_Threats`, `W_Space`, `W_Tempo`, `Aggression`, `Caution`, `Contempt`, `BotMode`, `TargetElo`, `Temperature` (spin 0–1000, default 10: the base temperature T₀ of §5.3 in centipawns at 2600 Elo; 0 plays the best candidate at every `TargetElo`), `BotMultiPV`, `BotSeed`, `BookFile` (string, default empty: the human opening
book of §5.6; an empty value or `<empty>` unloads it; a file that cannot be read or fails validation is answered with
`error` and leaves no book loaded; a loaded book is announced with `info string BookFile <entries> entries, <B> bands`).

### 6.2 Utility extensions

| Command | Reply |
|---|---|
| `perft <d>` | `perft {"depth":d,"nodes":n,"time_ms":t,"nps":r}` |
| `divide <d>` (alias: `go perft <d>`) | `divide {"depth":d,"nodes":n,"time_ms":t,"nps":r,"moves":{"e2e4":n,...}}` |
| `protocol` | `protocol {"version":N,"minor":m}`: the major version of this wire protocol (now 1) and its minor version (now 3). The major version changes when a reply loses or renames a field or a command changes meaning; new commands, options and fields raise only the minor version. Minor versions: 0 = no `minor` member (0.2.0 engines), 1 = request ids (above), 2 = tactical motifs (`motifs` command and the `motifs` field of `analyze_move`, §6.7), 3 = the `tablebase` field of `analyze_move` (§6.4, M12). `EngineClient.start()` sends it right after `uciok` and raises `EngineError` naming both versions when the engine's differs from the SDK's, or when the engine does not know the command (an engine older than the protocol version). Extra parameters → `error {"command":"protocol",...}` |
| `d` | `fen <FEN>` |
| `see <uci>` | `see {"move":uci,"value":cp}`: static exchange evaluation of a legal move (mover's gain) |
| `replay [quiet] (startpos\|fen <FEN>) [moves <m>...]` | `replay {"fen":start,"plies":[{"uci":u,"san":s,"fen":after,"check":b[,"quiet":b]},...],"outcome":o}`: replays a game without touching the current position (below) |
| `book [elo <n>]` | `book {"loaded":b,"band":lo,"total":t,"moves":[{"move":uci,"san":s,"count":c},...]}`: the book moves of the current position for the band of *n* (default `TargetElo`), most frequent first (ties: move code order); `band` is the lower bound of that band, `null` with no book loaded (then `moves` is empty) |
| `allocs` | `allocs {"count":n}`: global `operator new` calls since process start (diagnostic) |
| `motifs [quiet] [moves <m>...]` | `motifs {"fen":FEN,"moves":[uci...],"quiet_moves":[uci...],"motifs":[Motif...]}`: the tactical motifs of a line played from the current position (§6.7); moves are UCI or SAN as in `replay`; the current position does not change. With `quiet` the line continues by the neutral quiescence search to a quiet leaf, like an `analyze_move` line: those moves are `quiet_moves` (empty without `quiet`) and the plies count over `moves` then `quiet_moves`. An illegal move → `error {"command":"motifs","message":"ply <n>: illegal move <m>"}` |
| `bot_sample seed <s> draws <n> (weights <w>... \| elo <e> temperature <t0> complexity <c> scores <E>...)` | `bot_sample {"weights":[w,...],"draws":[{"u":u,"choice":i},...]}`: the bot sampler of §5.5 on given input, for parity tests (diagnostic). *s* 0..2⁶⁴−1 is used as is (0 is a valid seed here), *n* 1..1000, at most 256 weights or scores; with `scores` the weights come from §5.3 exactly as in a bot `go`. Weights and `u` are printed with 17 significant digits (exact round trip). Does not touch the bot's own stream |
| `bench [depth <d>]` | `bench {"depth":d,"positions":8,"nodes":n,"time_ms":t,"nps":r,"per_position":[n1,...,n8]}` |

`bench` searches 8 fixed positions (startpos, Kiwipete, the perft suite positions 3–6, a Greek-gift middlegame and a rook endgame) to depth *d* (default 10, range 1..20) with the neutral personality, MultiPV 1 and a cleared hash and history before **each** position, always on a 16 MB table (the user's Hash size is restored afterwards). Node counts therefore depend only on the code and *d*, not on earlier commands or the `Hash` size, and `nodes` is the engine's **signature**: any change to search or evaluation that alters it must be explained. The engine's personality is restored afterwards. `nps` = nodes × 1000 / max(1, time_ms). A `bench` interrupted by `stop` or `quit` answers `error {"command":"bench",...}` and never reports partial node counts as a signature (piped scripts should end at EOF, which lets it finish).

At the end of every `go`, before `bestmove`, the engine emits `info string search nodes <n> aspiration_researches <k>`.

**`replay`** turns a game into positions for PGN import and export (§7, `regence_sdk/pgn.py`). The start position is
read and validated exactly like `position`. Each move may be UCI (`e2e4`, `e1h1` under Chess960) or SAN (`Nf3`,
`exd6`, `e8=Q`, `O-O`; `0-0`, `e8Q` and `exd6e.p.` are accepted; trailing `+`, `#`, `!` and `?` are ignored). Each ply
is answered with the move in the protocol's UCI notation, its SAN with check marks (`Qxf7#`), and the FEN after it.
A SAN token must equal the SAN of exactly one legal move (minimal disambiguation, check marks ignored); the engine
compares it with the SAN of every legal move instead of parsing it, so a malformed token is simply not found.
`check` tells whether the side to move is in check after the move. With the keyword `quiet`, every ply also gets
`quiet`: true when the position after it is not in check and the quiescence search of the neutral evaluation
(`Searcher::quiescence_line`, the same one that gives `analyze_move` its quiet leaves) finds no capture better than
standing pat. This is the quiet-position filter of the M10 tuning dataset; it costs one quiescence search per ply
and may use the transposition table, so it is off by default. `outcome` describes the final position: `null` (game goes on), `"checkmate"`, `"stalemate"`,
`"insufficient_material"`, `"fifty_moves"` or `"threefold_repetition"`. An illegal, ambiguous or malformed move
is answered with `error {"command":"replay","message":"ply <n>: illegal move <m>"}` (n counts from 1). The current
position never changes, whether the command succeeds or fails.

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
1. MultiPV-*k* search of the root. With Syzygy tables loaded, this search and the one of step 2 rank and filter their root moves like `go` (§4, Tablebases): `best` keeps the tablebase result, the played move is ranked on its own, and both lines show their tablebase values unless they are mates. `multipv` can then be smaller than requested (only the moves of the best rank are searched).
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
                         "king_safety":int,"threats":int,"space_and_outposts":int,"tempo":int}},
 "motifs":{"best":[Motif...],"played":[Motif...]},
 "threat":null | {"move":uci,"san":SAN,"score_cp":int,"mate":int|null,"gain_cp":int,"pv":[uci...],
            "motifs":[Motif...]},
 "tablebase":null | {"pieces":int,"best":WDL,"played":WDL}}
```

`motifs` (protocol 1.2, §6.7): the motifs of the best line and of the played line, each line being the candidate's
`pv` followed by the quiescence extension that leads to its quiet leaf (step 3). With `is_best` both lists are equal.

`threat` (protocol 1.2, M16): what the opponent would play if the mover could pass. Step 4, after the leaves: from
the root with a null move (the opponent to move, no en passant square), a MultiPV-1 search with the neutral
personality to depth max(1, d − 2), or a quarter of `movetime` when no depth is given. `move`, `san`, `score_cp`,
`mate` and `pv` describe its line from the opponent's point of view; `gain_cp = normalized(best) + normalized(threat)`
is how much worse passing is for the mover than the best move (≥ 0 up to search noise); `motifs` are the motifs of the
threat line (`pv` plus its quiescence extension) played from the null-move position, ply 0 being the threat move.
`null` when the mover is in check (a pass is illegal) or the search gives no line. `nodes` and `time_ms` cover all
searches. The threat search runs last (after the leaf lines are fixed), so it changes nothing else in the reply,
and the searcher's move-ordering and correction histories are saved before it and restored after it
(`Searcher::histories`), so it does not change the next analysis either beyond what it leaves in the shared
transposition table.

`tablebase` (protocol 1.3, M12) is present (not null) when the root was ranked by the tables: `pieces` on the board, `best` = the result with best play and `played` = the result after the played move, both from the mover's point of view. `WDL` is one of `"win"`, `"cursed_win"` (a win that the 50-move rule turns into a draw), `"draw"`, `"blessed_loss"` (a loss saved by the 50-move rule) and `"loss"`, decided with DTZ and the root's 50-move counter (WDL alone when a DTZ table is missing).

`Candidate = {"move":uci,"san":SAN,"score_cp":int,"mate":int|null,"normalized_cp":int,"depth":int,"pv":[uci...],"pv_san":[SAN...]}` (side-to-move POV; a mate maps to `score_cp = ±(10000 − m)`).

`delta_trace.terms[d] = σ·(played_leaf_trace.terms[d].cp − best_leaf_trace.terms[d].cp)`, with σ = +1 if the mover is white, −1 if black (mover POV: negative means the played move is worse in that domain). `delta_trace.total = Σ_d delta_trace.terms[d] = σ·(played_leaf_trace.total − best_leaf_trace.total)`. `delta_cp = max(0, normalized(best) − normalized(played))`.

`depth` is the deepest completed iteration of the MultiPV search; `multipv` is the effective number of lines (= `len(candidates)`); `nodes` and `time_ms` cover all searches (including the threat search); `best` equals `candidates[0]` unless step 2 promoted the played move. The reply is emitted as soon as the searches finish (no buffering); traces and JSON formatting take well under 50 ms.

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

Omitted keys keep their current value; unknown keys produce an `error`. The change takes effect for the next search (hot-swap; the TT is cleared when a score-relevant field changed, §4). Output: `personality <json>` echoing the full effective personality in the same schema.

Rules:
- `weights` accepts all eight term names, including `king_safety` (the base $w_{ks}$ of §5.1). `ks_own` is `Caution` and `ks_enemy` is `Aggression`; `set_personality` and `setoption` edit the same state.
- Value types and ranges: `name` is a non-empty string of at most 64 printable ASCII characters without spaces. Each weight, `ks_own` and `ks_enemy` is an integer in [0, 400]; `contempt` is in [−500, 500]. Under `bot`: `enabled` is a boolean, `target_elo` an integer in [400, 3200], `temperature` in [0, 1000], `multipv` in [1, 32], and `seed` in [0, 2147483647]. Numbers must be integers (`100.0` and `1e2` are rejected).
- Validation is **atomic**: any error (malformed JSON, unknown or duplicate key, wrong type, out-of-range value, trailing characters) produces `error {"command":"set_personality","message":...}` and changes nothing. Messages from the JSON parser include the byte offset.
- `set_personality json {}` is a valid no-op that echoes the current personality. A changed `bot.seed` reseeds the sampler.
- The echo always contains every key: `name`, `weights` (all 8 terms), `ks_own`, `ks_enemy`, `contempt`, and `bot` with all 5 fields.

The JSON parser (`core/include/json.hpp`) is a small recursive-descent reader written for this project (MIT, no dependencies). It handles objects, arrays, strings (with `\uXXXX` escapes and surrogate pairs, encoded to UTF-8), numbers, `true`/`false`/`null`, a nesting limit of 32 and rejection of duplicate keys. It runs only when a command arrives, never in the search.

### 6.6 Implementation status (known deviations from this spec)

Every known deviation from this spec has been closed; the list records where each was resolved. New deviations are added here together with a `TODO.md` task.

- ~~`analyze_move` / `set_personality`~~: done in M4. `explain` is kept as a legacy command (§6.4).
- ~~`trace` / term key `space`~~: done in M2 (`eval_json`, `space_and_outposts`; `trace` kept as an alias).
- ~~Complexity κ and weights~~: done in M4 (§5.2).
- ~~Aspiration windows / board-history reservation~~: done in M3.

### 6.7 Tactical motifs (M16)

The coach names the tactic behind a move ("the knight fork on d4") instead of only the evaluation domains that
moved. Motifs are found by pure analysis of a line of moves and of the positions along it
(`core/src/motifs.cpp`); the evaluation and `EvalTrace` do not change (§3.4), and the detector runs only after a
search, never inside it.

**Notation.** A line is the moves m₀, m₁, … played from the position P₀; Pₖ is the position before mₖ, and the
mover of mₖ is S (the attacker of that ply), E the other side. Piece values for comparisons: pawn 1, knight 3,
bishop 3, rook 5, queen 9, king 100. A piece is *attacked* by a side when one of that side's pieces attacks its
square in the current occupancy (pins and x-rays are not looked through); *defended* likewise by its own side.
The *balance* of S in a position is S's material minus E's (pawn 100, knight and bishop 300, rook 500, queen 900).
The line **confirms** a motif of ply k with threshold T when the line ends in checkmate of E, or the balance of S
in the final position minus its balance in Pₖ is at least T. A *target* of a piece of S that has just moved is an
E piece that it attacks and that is the king, or is worth more than the moved piece, or is not a pawn and not
defended. Only the first 12 plies of a line are examined.

| Motif | Rule at ply k (S makes mₖ, Pₖ₊₁ after it) | Confirmation | `squares` |
|---|---|---|---|
| `hanging_piece` | k ≤ 1 (S's first move in the line: later captures of undefended pieces collect what a tactic won); mₖ captures a knight, bishop, rook or queen of E that no E piece defended in Pₖ, and is not a recapture (m₀ was not a capture on the same square) | T = 200 | captured piece |
| `fork` | the moved piece has at least two targets in Pₖ₊₁, and either E's reply mₖ₊₁ captures the moved piece and S captures back on its square at ply k+2 (the fork forced a losing capture), or mₖ₊₁ does not capture the moved piece and S captures on the square of one of the targets (not the king) at ply k+2 or k+4 | T = 200 | moved piece, then the targets |
| `pin` | a *pin*: in Pₖ₊₁ a bishop, rook or queen of S has on one of its rays first an E piece X (not the king, not a pawn) and right behind it an E piece Y that is the king or worth more than X. Reported when (a) the pin did not exist in Pₖ (same three squares) and S captures on X's square at ply k+2 or k+4 (a pin that merely stands is often beside the point of the line); or (b) the moved piece attacks a pinned X that is worth more than the moved piece or not defended; or (c) E attacks the moved piece's square, one of its attackers is pinned to the king (here X may be a pawn), and E has no legal move that captures there | T = 100 | the pinning piece, X, Y |
| `skewer` | the moved piece is a bishop, rook or queen; on one of its rays the first piece X and the piece right behind it Y belong to E, X is the king or worth more than Y, Y is not a pawn; and at ply k+2 the same piece captures on Y's square | (the capture) | moved piece, X, Y |
| `discovered_attack` | an *uncovered attack*: another bishop, rook or queen L of S attacks an E piece X in Pₖ₊₁ through the square the moved piece left, it did not attack X in Pₖ, and X is the king, or worth more than L, or not a pawn and not defended. Reported when it is exploited: S captures on X's square at ply k+2 or k+4, or, when X is the king, S captures anything at ply k+2 | T = 200 | L, X, the square left |
| `discovered_check` | an uncovered attack whose X is the king (exploited or not) | T = 100 | L, king, the square left |
| `double_check` | the E king is attacked by two pieces of S in Pₖ₊₁ | none | the two checkers, king |
| `removal_of_defender` | mₖ captures an E piece D that is not a pawn, with a piece other than the king worth at least as much as D (winning the defender outright is not the point), and does not give check (with a check, its tempo wins X, not the missing defender); in Pₖ, D was the only defender of an E piece X (not the king); S captures on X's square at ply k+2 | T = 200 | D's square, X |
| `deflection` | mₖ gives check, or E captures on mₖ's destination with mₖ₊₁ (a sacrifice taken); E's mₖ₊₁ moves a piece D (a king that captures on mₖ's destination is attracted, not deflected); D attacked a square z in Pₖ₊₁ (z neither mₖ's nor mₖ₊₁'s destination) and no longer attacks it in Pₖ₊₂; mₖ₊₂ moves a piece of S to z and captures there, or mates there when D is not the king (a check that only moves the king before a quiet mate is a mating pattern) | T = 200 | mₖ's destination, z |
| `attraction` | E answers mₖ by capturing on its destination with the king or the queen; mₖ₊₂ gives check to that king or attacks that queen | T = 200 | the sacrifice square |
| `trapped_piece` | E is not in check in Pₖ₊₁ and has a knight, bishop, rook or queen X attacked by S such that its own square and every square X can legally move to are *lost*: attacked by an S piece worth less than X, or attacked by S and not defended by E (after X has moved there); S's move created the threat (X stood elsewhere in Pₖ or was not attacked there), X has at least one legal move (without one it is pinned or simply hanging), and S captures X at ply k+2 (where it stands or where mₖ₊₁ moved it). A piece is reported once | T = 200 | X |
| `mate` | Pₖ₊₁ is checkmate (k is the last ply of the line) | none | E king, mating piece |
| `back_rank_mate` | `mate` with the E king on E's first rank, given by a rook or queen of S on that rank that is not next to the king, and every square on E's second rank at most one file from the king occupied by an E piece | none | E king, mating piece |
| `smothered_mate` | `mate` by a knight with every square next to the E king occupied by an E piece | none | E king, knight |
| `intermezzo` | k = 1: E's m₀ captured on a square c and S has a legal move that takes back on c, but m₁ is not the recapture: it gives check or captures (deeper in a line the pattern is part of a combination); a quiet check that E captures with m₂ is not one (a sacrifice that draws a defender away is a deflection); S captures on c at ply 3 | T = 100 | m₁'s destination, c |
| `x_ray` | mₖ moves to a square c; E's mₖ₊₁ captures on c with a piece other than the king, from a square r; S's mₖ₊₂ captures on c with a bishop, rook or queen L, not the piece of mₖ, and r lies between L's square and c (L attacked c through an E piece) | T = 100 | L's square, c, r |
| `overloaded_defender` | mₖ captures an E piece on x with a more valuable piece (a plain trade is not the point); E's mₖ₊₁ captures on x with the piece D from square d; in Pₖ, D guarded x and was the only defender of another E piece Y (not the king) on y; from x, D no longer attacks y; S captures on y at ply k+2 | T = 200 | d, x, y |

`Motif = {"motif":name,"ply":k,"side":"white|black","move":uci,"san":SAN,"squares":[sq...],"pieces":[p...]}`
(`side` = S, `move` = mₖ; `pieces[i]` is the FEN letter of the piece on `squares[i]` in Pₖ₊₁, `null` for an empty
square; for `hanging_piece` and the defender D of `removal_of_defender` it is the piece mₖ captured there). Where `squares` lists several targets or checkers, they are ordered by square index as seen from S
(a1 = S's own left corner, so the colour mirror of a line has the mirrored squares in the same order). A list is
ordered by ply, then by the table's order; one ply has each motif at most once. A mate at ply k by the
side whose first move in the line is ply f (0 or 1) is a mate in (k − f) / 2 + 1 moves (the coach derives *mate in
N* from it).

Not detected: interference, and clearance (tried in M16: 64.6 % recall at 9.2 % precision against the `clearance` tag; the pattern is part of most combinations and Lichess tags only the cases where the vacated square is the point).

## 7. Python SDK contracts

- `EngineClient`: `start/quit/__aenter__/__aexit__`, `is_ready`, `new_game`, `set_option(s)`, `set_position`, `go`, `go_infinite` + `stop`, `eval_json`, `analyze_move`, `set_personality`, `perft`, `restart`. One `asyncio.Lock`; a timeout on every read; `kill()` on shutdown failure.
  - **Pipe integrity.** A command whose answer was not fully read leaves the engine's late lines in the pipe, and the next command would read them as its own answer. So a read that does not complete (timeout, cancellation of the awaiting task, engine exit) **poisons** the client: the engine process is killed at once, `running` becomes False, the failing call raises `EngineError` (the cancellation is re-raised as is), and every later command raises `EngineError` naming the original cause without touching the pipe. An `error {...}` line or an invalid payload does not poison: the line was read whole and the pipe is in step. `restart()` (also allowed on a healthy client) closes the process and starts a fresh one with the constructor settings (hash, book); options and personality set afterwards are not replayed, the caller sets them again.
- `EnginePool(size, *, path, max_waiting, health_timeout, hash_mb, command_timeout, book)`: *size* engine
  processes for concurrent work (a coaching server, batch analysis). `async with pool.acquire() as client:` lends
  one client exclusively; `await pool.run(job)` is the same for `job(client)`. Before a client is lent it is
  checked: a client that is not `running` (poisoned or exited) or does not answer `isready` within
  *health_timeout* seconds is replaced by `restart()` (`pool.restarts` counts these), so a hung or crashed engine
  costs the one request that met it, never the next one. The client always goes back to the pool, also when the
  job raised. **Backpressure:** at most *max_waiting* callers (default 4 × *size*) wait for a free client; the
  next one gets `EnginePoolFull` (an `EngineError`) at once instead of queueing without bound. `close()` (or
  leaving `async with pool`) quits every engine; a closed pool raises `EngineError`. A lent client's options and
  personality are the caller's business: the pool does not reset them (use `new_game()`/`reset_profile()`).
- `CoachInterpreter.interpret(raw: AnalyzeMoveResult) → MoveExplanation`: classification from expected-score loss $\Delta W = W(E_{best}) - W(E_{played})$ (clamped at 0, $E$ = `normalized_cp`) with $W(cp) = 50 + 50\,(2/(1+e^{-0.00368208\,cp}) - 1)$.
  - Bands (percentage points): **best** if `is_best` or `delta_cp == 0`; else **excellent** ΔW < 2; **good** 2 ≤ ΔW < 10; **inaccuracy** 10 ≤ ΔW < 20; **mistake** 20 ≤ ΔW < 30; **blunder** ΔW ≥ 30. (The earlier draft's "good < 5" left 5–10 unassigned; it is folded into *good*.)
  - Mate overrides, applied first: the played move allows a forced mate against the mover (`played.mate < 0`) while the best move does not ⇒ **blunder**. The best move mates (`best.mate > 0`) and the played move does not ⇒ **blunder** if `played.normalized_cp < 300`, else **mistake** (a missed mate in a won position).
  - Centipawn floor: `delta_cp ≥ 200` ⇒ at least **mistake**.
  - Tablebase override (when `tablebase` is present, applied before everything else): outcomes are ordered loss < draw < win, where `cursed_win` and `blessed_loss` count as draws (the 50-move rule decides). A played outcome worse than the best outcome ⇒ **blunder**, motif **tactical**, and the first insight (term `tablebase`) says in Russian what the move gave away (a win, or a draw), naming the 50-move rule for a cursed win or blessed loss. An equal outcome keeps the score-based classification (both scores are the same tablebase value, so the move is normally **best**); the summary of a best move then states the tablebase result.
  - Root causes (`insights`), for a move classified good or worse (none for **best** and **excellent**: a move within 2 points of expected score is not nit-picked, TODOME 7): the `delta_trace` terms with a loss of at least 15 cp (tempo excluded), most negative first, at most 3, each explained in Russian from leaf feature differences (pieces lost or not won, hanging/threatened pieces, pawn-shield and open files, king attack units, isolated/doubled/backward/passed pawns, mobility, outposts, open files, space). Mate insights come first.
  - The motif is **tactical** when a mate is involved, or when material + threats account for ≥ 50 % of the summed losses (negative delta_trace terms, tempo excluded: the leaf tempo flips with the parity of the PV length); **positional** otherwise; **none** for the best move.
  - `summary` is one or two sentences in the coach's language: the classification, the loss in pawns versus the best move, and the main root cause; for an excellent move only the first sentence.
  - **Player level** (M18, TODOME 13, 2026-11-28): `CoachInterpreter(player_elo=…)` adapts the presentation, never
    the judgement. The classification, its thresholds, the tactics and the *term* of every insight are the same at
    every level (so the main cause of §11.2 is too); the level sets how many causes are listed and in which words.
    | Level | `player_elo` | Causes (`insights`) | Words |
    |---|---|---|---|
    | beginner | below 1200 | at most one in all (a mate insight, else the main domain) | the plain phrases (`simple_*` in `coach_texts.py`): what is lost, unprotected or attacked, no evaluation terms: never "outpost", "pawn structure", "pawn shield", "mobility", "passed pawn", "space", "semi-open" (Ukrainian: «форпост», «пішаков…», «рухлив…», «мобільн…», «прохідн…», «простір» / «простор…», «напіввідкрит…») |
    | club | 1200–1799 | mate insights and at most two domains | as for advanced |
    | advanced | 1800 and above, or no `player_elo` | mate insights and at most three domains (the behaviour before levels) | the full phrases |

    The plain phrase of a domain follows the same case analysis as the full one (§7 above: which feature of the
    quiet leaves differs) and maps several cases to one phrase, about 15 per language. `regence-coach`, its
    `profile` and `train` take `--elo N` for this.
  - **Typical at your level** (M18, book part; the M17 human model will extend it beyond the opening): with a
    `player_elo` and a loaded human book (§5.6), `explain_move` (and so `coach_game`) asks the engine's `book` for the
    position before the move twice, for the player's band and for the top band (`book elo 2900`). When the player's
    band has at least `Thresholds.typical_min_games` = 30 games there, the explanation gets
    `typical = {band, games, share, strong_band, strong_move, strong_san, strong_share, message}`: `share` = percent
    (rounded) of those games in which the played move was chosen (0 when it is not in the book), and, when the top
    band is another band with at least 30 games, its most frequent move and that move's share. The `message` is
    appended to `summary` as its last sentence: "At your level 35 % of players play this. Players rated 2200+
    (Lichess) most often choose e4 (55 %)." The bands are Lichess ratings, as in the book; `player_elo` is taken as given.
    Without `player_elo`, without a book, or out of book: `typical` is `null` and no `book` command is sent.
- **Sparring** (M18, `regence_sdk/sparring.py`; the M17 human model will replace the bot later): a game against a
  bot of the player's level that starts from a chosen position and ends with a review of the player's moves.
  - `Sparring(client, *, player_elo, color="white", fen=None, opening=(), profile=None, seed=None, language="en")`:
    the start is `fen` (default the initial position) followed by the `opening` moves (UCI or SAN, checked with
    `replay`); the bot is `profile` (default the `club_1400` preset) with `target_elo = player_elo`, through
    `BotSelector` with `seed` (so it opens from the human book of that level, §5.6). `Sparring.from_exercise(client,
    exercise, *, player_elo, ...)` starts from a training exercise (§7 training set: its `FEN` tag, the player is the
    side to move there).
  - `await start()` plays the bot's move when the bot is to move. `await play(move) -> SparringTurn{player_san,
    bot_san, outcome}`: the player's move (UCI or SAN; an illegal one raises `EngineCommandError` and changes
    nothing), then, unless the game is over, the bot's reply. `outcome` is the `replay` outcome (§6.2) or `null`;
    `resign()` ends the game for the player. `result` is `1-0`, `0-1`, `1/2-1/2` or `*`.
  - `pgn() -> PgnGame`: the whole game from `fen` (tags `Event "Regence sparring"`, `White`/`Black` = `Player` and
    `Regence <elo>`, the player's `WhiteElo` or `BlackElo`, `SetUp`/`FEN` when not the initial position, `Result`).
    `await review() -> CoachedGame`: `coach_game` on the moves played after the opening, the player's side only, with
    `CoachInterpreter(language, player_elo)`, so the review speaks to the player's level (§7 above).
  - Command line `regence-coach spar --elo N [--color white|black] [--fen FEN] [--opening "e4 e5 Nf3"]
    [--exercise training.pgn --number K] [--seed S] [--lang en|uk] [--engine PATH] [-o game.pgn]`: prints the board
    (text, from the player's side) and reads the player's moves from stdin (`resign` gives up, end of input stops
    the game unfinished); at the end it prints the result and the review's summaries and writes the reviewed game
    as PGN to `-o` (or stdout). Exit codes as the other subcommands (1 bad PGN, 2 no engine) and 5 for a bad start
    (illegal opening move or FEN, no such exercise).
  - **Tactics** (M16, from `analyze_move.motifs`, §6.7; empty with an engine below protocol 1.2): `tactics` lists at
    most one *allowed* and one *missed* `TacticInsight = {motif, kind: "allowed"|"missed", ply, move, san, squares,
    pieces, message}`, allowed first, for a move classified inaccuracy, mistake or blunder. The coach names only the
    motifs whose precision against the Lichess tags is at least 50 % (§11.4), both on the puzzles' solution lines and
    among what it would name through `analyze_move` at depth 10: `hanging_piece`, `fork`, `pin`, `skewer`,
    `discovered_attack`, `discovered_check`, `double_check`, `deflection`, `attraction`, `trapped_piece`,
    `back_rank_mate`, `smothered_mate`, `intermezzo`, `x_ray` and `overloaded_defender` (no Lichess tag of its own:
    Lichess tags it `deflection` or `attraction`, its precision is measured against those). Not named:
    `removal_of_defender` (60.3 % on solution lines, 40.1 % through `analyze_move`: the quiescence tail of a line is a
    run of exchanges, where a captured defender is rarely the point)
    (a mate itself is the mate insight above). *Allowed*: the first such motif of the played line made by the
    opponent at ply 1 or 3 (the two replies to the played move; mate patterns at any ply). *Missed*: the first such
    motif of the best line made by the mover at ply 0 or 2, unless the played line has the same motif made by the
    mover. "First": a mate pattern (`back_rank_mate`, `smothered_mate`) before anything else (the line ends in it),
    then by ply, then the more specific motif first (`double_check`, then `discovered_check`, which are also
    discovered attacks; `overloaded_defender`, which is also a deflection), then the table of §6.7 (measured through `analyze_move`, §11.4: by table order alone the coach
    never named a discovered or double check). The message names the move, the squares and the
    pieces (`coach_texts.py`, both languages). When no mate is involved and `tactics` is not empty, the second
    sentence of `summary` is the first tactic's message instead of the first insight's: the motif comes first, the
    `delta_trace` domains stay in `insights` as supporting detail. The classification, `motif` (tactical /
    positional) and `insights` do not change, so the M15 metrics (§11.2) do not either.
  - **Ignored threat** (kind `"threat"`, listed first): the played move is an inaccuracy or worse, `threat.gain_cp`
    ≥ 100 and the opponent's reply in the played line (`played.pv[1]`) is the threat move. The message names the
    threat move and, when the threat line has one, the named motif the opponent makes at ply 0 or a mate pattern
    it ends in ("the move ignores the threat Nc7+ (a fork)"; same order as above). An *allowed* motif made by that same move is then not listed again.
  - Language: `CoachInterpreter(language="en" | "uk")`, English by default (owner decision 2026-11-30: English and
    Ukrainian only, no Russian anywhere). The language changes only the words: the classification, motif, root causes
    and their order are the same. Every phrase lives in `regence_sdk/coach_texts.py` (`EnglishTexts`,
    `UkrainianTexts`, one method per phrase, the `CoachTexts` protocol). English writes pawns with a decimal point
    (`1.2 pawns`, `1.0 pawn`); Ukrainian with a comma and the genitive (`1,2 пішака`). The Ukrainian chess terms are
    those of the Regence platform's Ukrainian catalog (тура, лінійний удар, зв’язка, спертий мат).
- `BotSelector.decide(analysis) → BotDecision`: implements §5.2–5.4 exactly. Presets live in `regence_sdk/personalities/*.json`, validated by `BotProfile`.
- `EngineClient.replay(moves, fen=None) → ReplayResult`: the `replay` command (§6.2).
- `EngineClient.motifs(line, fen=None, moves=None) → MotifsResult`: the `motifs` command (§6.7) on the position
  `fen` + `moves`. `Motif`, `MotifLines` and `MotifsResult` validate the engine's JSON exactly;
  `AnalyzeMoveResult.motifs` is a `MotifLines`, or `None` from an engine below protocol 1.2.
- Book (§5.6): `EngineClient(book=True)` loads the book shipped in `regence_sdk/books/human.rgbook` at start when
  that file exists (`book=False`: none, a `Path`: that file); `load_book(path | None)`, `book(fen=None, moves=None, *, elo=None) → BookResult`.
  `BotProfile.book` (default `true`): `BotSelector.choose_move` first asks `book(elo=target_elo)` for the position;
  when it has moves, it draws `u = rng.random()` and takes the first move whose cumulative count share exceeds `u`
  (moves in the engine's order), then the time noise as in §5.5 with complexity 0 and the opening factor 0.5
  (book moves are quick). The `BotDecision` then has `source: "book"`, `analysis: null`, `candidates` with the book
  moves (their share as probability, `normalized_cp` 0), `temperature` 0 and `blunder_cap` 0. Otherwise it searches
  as before (`source: "search"`). Without a book or with `book: false` the random stream is exactly as before.
- PGN (`regence_sdk/pgn.py`, written from scratch, export format of the PGN standard):
  - `parse_pgn(text) → list[PgnGame]`: tags in file order (with `\"` and `\` escapes), the mainline moves as
    written, the comments after each move (`{…}` and `;` comments, several per move allowed), NAGs (`$n`; the
    suffixes `! ? !! ?? !? ?!` become `$1 $2 $3 $4 $5 $6`), a comment before the first move, and the result. Move
    numbers are skipped. Variations `( … )` are skipped (nested ones too). A malformed game raises `PgnError`
    with its line number.
  - `write_pgn(game) → str`: tags in their order (the `Result` tag always equals the game result), a blank line,
    movetext with move numbers (`12...` when Black moves first or after a comment; a number is never separated
    from its move by a line break), lines of at most 80 characters,
    a blank line after the game. A `}` inside a comment is written as `)`. `parse_pgn(write_pgn(g)) == g` for
    every game without variations.
  - `replay_game(client, game) → ReplayResult`: positions of the game from its `FEN` tag (or the start
    position).
  - `coach_game(client, game, *, depth=12, multipv=3, side=None) → CoachedGame`: `CoachInterpreter` on every move
    (of one side when `side` is given), with the history of the game as `position … moves`. The returned game
    keeps the original comments and appends the summary (in the coach's language) as one more comment; inaccuracy, mistake and
    blunder add the NAGs `$6`, `$2` and `$4`.
  - `game_report(coached) → GameReport` (`regence_sdk/report.py`): per side that was coached, the number of
    moves, the count of every classification, the average centipawn loss (mean `delta_cp`, ACPL), the average
    expected-score loss ΔW, and the **accuracy**: the mean over the moves of
    `clamp(103.1668·e^(−0.04354·ΔW) − 3.1669, 0, 100)` (ΔW in percentage points; a best move scores 100, a move
    losing 30 points about 24). `key_moments`: the three moves with the largest ΔW (ties: earlier first), with
    their move number (`12.` / `12...`), SAN, classification and summary. `game_report(coached, language="en")`:
    `language` and `summary`, one sentence per
    side, e.g. "White: accuracy 87%, 1 blunder, 2 inaccuracies." or «Білі: точність 87 %, 1 груба помилка,
    2 неточності.» (mistakes and inaccuracies are named only when present; "no mistakes" / «без помилок»
    otherwise). `report_tags(report)` gives the PGN tags `WhiteAccuracy`/`BlackAccuracy`
    (one decimal) and `WhiteACPL`/`BlackACPL` (integers) for the sides that were coached.
- **Player profile** (M18, `regence_sdk/profile.py`): `player_profile(games, player=None, language="en") →
  PlayerProfile` over coached games (`CoachedGame`, from `coach_game`). Nothing is stored: the profile is computed
  from the games given.
  - The player's moves: in each game the coached moves of the side whose `White` or `Black` tag equals `player`
    (case and surrounding blanks ignored; a game without the player is skipped); with `player=None` every coached
    move. An *error* is a move classified inaccuracy, mistake or blunder.
  - `games`, `moves`, `errors`, `counts` (per classification), `accuracy` (mean `move_accuracy`), `acpl`.
  - `phases`: `opening` (full-move number ≤ 12 in the position before the move), `endgame` (otherwise, when the
    knights, bishops, rooks and queens of both sides together are worth at most 26 pawns: 3, 3, 5, 9), `middlegame`
    otherwise; per phase the moves, errors and accuracy.
  - `tactics`: per error the named tactics of its explanation (§7 tactics), counted as `allowed` (kinds threat and
    allowed) or `missed`, per motif. `domains`: per error the term of its first insight (`mate` or a domain).
  - `time` (`null` without clocks): when the player's moves carry `[%clk h:mm:ss]` comments, the time used by a move
    is the player's previous clock minus this one plus the increment of the `TimeControl` tag (`base+inc`, else 0);
    buckets `fast` (< 10 s), `normal` (10–60 s) and `slow` (> 60 s) with their moves and errors. The first move of
    each side has no previous clock and is not counted.
  - `weaknesses`: at most three, the categories with the most errors among "allowed motif M", "missed motif M"
    and "domain D", each with at least 2 errors; ties by the summed expected-score loss ΔW of those errors, then
    by name. Each has a sentence in `language` (`coach_texts.py`). `summary`: the lines the command prints.
  - Command line `regence-coach profile <games.pgn> [--player NAME] [--depth 12] [--multipv 3] [--lang en|uk]
    [--engine PATH]`: coaches the games (the player's side only when `--player` is given) and prints the profile
    as text (UTF-8) on stdout. Exit codes as below; 3 when `--player` occurs in none of the games.
- **Training set** (M18, `regence_sdk/training.py`): the player's own mistakes as "find the best move" exercises in
  a PGN file; the schedule lives in the file's tags, there is no database.
  - `exercises(games, player=None, *, today=None) → list[PgnGame]`: one game per move of the player (as in
    the profile) classified mistake or blunder: tags `Event "Regence training"`, `Site` = the source game's `Site`,
    `Date` = its `Date`, `White`/`Black` as in the source, `Result "*"`, `SetUp "1"`, `FEN` = the position before
    the move, `PlyCount`, then `Mistake` (the SAN played), `Solution` (the best move's SAN), `Due` (today,
    `YYYY.MM.DD`), `Interval "0"` and `Reps "0"`. The movetext is the best line (`best_line_san`), with the coach's
    summary of the mistake as the comment before the first move.
  - Merge (`merge(old, new)`): an exercise is identified by its `FEN` tag; an exercise already in the file keeps
    its schedule tags, new ones are appended; the result is ordered by `Due`, then by file order.
  - Review (`review(exercise, correct, today)`): Leitner-style intervals in days 1, 3, 7, 14, 30, 60, 120: a correct
    answer moves to the next interval (staying at 120), a wrong one back to 1; `Due` = today + interval,
    `Reps` + 1. `due(exercises, today)` lists the exercises whose `Due` is not after today, in order.
  - Command line: `regence-coach train <games.pgn> --player NAME [-o training.pgn] [--depth] [--multipv] [--lang]
    [--engine]` coaches the player's moves and writes (or merges into an existing `-o` file) the exercises;
    `regence-coach review <training.pgn> --list` prints the due exercises (number, FEN, mistake) and
    `regence-coach review <training.pgn> <n> right|wrong` records the answer to the n-th due one (1-based) and
    rewrites the file.
- **Lichess import** (M18, `regence_sdk/lichess.py`, standard library only): `fetch_games(username, max_games=20,
  *, rated_only=True, perf=None, opener=urlopen) → str` downloads the player's latest games as PGN from the public
  API `GET https://lichess.org/api/games/user/{username}` with `max`, `rated`, `perfType` (e.g. `blitz,rapid`),
  `clocks=true` (the `[%clk]` comments the profile uses), `evals=false`, `opening=false`, header
  `Accept: application/x-chess-pgn` and a generic `User-Agent`. No token, no credentials, nothing stored. The username
  must match `[A-Za-z0-9_-]{2,30}`; HTTP 404 raises `LichessError("no such player")`; HTTP 429 (rate limit) waits
  60 s once, as the API asks, then raises `LichessError` if limited again. This request is the only data that
  leaves the machine. Command line: `regence-coach fetch <username> [--max 20] [--perf blitz,rapid] [--casual]
  [-o games.pgn]` (stdout by default); exit 4 on a Lichess error.
- Command line `regence-coach <in.pgn> [-o out.pgn] [--depth 12] [--multipv 3] [--side white|black] [--lang en|uk]
  [--engine PATH]`
  (`regence_sdk/cli.py`, also `python -m regence_sdk.cli`): every game of the file is coached (`coach_game`), its
  report's tags are added (replacing tags of the same name), and the report's summary (in `--lang`, default
  English) becomes the comment
  before the first move (followed by the original one, if any). The result is written as UTF-8 PGN to `-o` or
  stdout; progress goes to stderr. `--jobs N` (default up to 4, one per processor) coaches the games on N engine
  processes (`EnginePool`); every game starts with `ucinewgame` on its engine, so the output does not depend on N or
  on the order the games finish in (they are written in file order). `profile` and `train` take `--jobs` as well. Exit codes: 0 done, 1 the PGN is invalid (the `PgnError` with its line), 2 no
  engine was found.

## 8. Verification matrix

| Property | Test file |
|---|---|
| perft (startpos d1–5, Kiwipete, EP/castling/promotion positions) | `test_engine_uci.py` |
| UCI handshake, `go` limits, `stop`, MultiPV distinct and sorted, mates found | `test_engine_uci.py` |
| Mirror symmetry (50 FENs), exact decomposition, feature detection | `test_eval_trace.py` |
| SEE, mates, WAC tactics, MultiPV, TT reuse, allocation discipline, searches independent of earlier searches (pawn cache) | `test_search.py` |
| `analyze_move` schema and `delta_trace` exactness, complexity formula, `set_personality` validation and hot-swap, reply latency | `test_uci_extensions.py` |
| Classification on real FENs, tactical vs positional motif, Ukrainian summaries, English (the default) with the same verdicts (tablebase verdicts: `test_syzygy.py`) | `test_coach_explanations.py` |
| Softmax maths, Elo/complexity monotonicity, Tal vs Petrosian divergence (seeded) | `test_bot_personalities.py` |
| `bench` determinism and signature; 8 concurrent clients × 50 mixed commands; 10,000-search soak with RSS sampling | `test_stress.py` |
| Syzygy options, WDL probes in search (`tbhits`, tablebase scores), DTZ root ranking under the 50-move rule, `SyzygyProbeLimit`, bench independent of `SyzygyPath`, `analyze_move` `tablebase` and the coach's tablebase override (skipped without `REGENCE_SYZYGY_PATH`) | `test_syzygy.py` |
| Pondering (`ponderhit`, `stop`, clock from ponderhit, EOF), `Move Overhead`, `Threads`, `UCI_LimitStrength`/`UCI_Elo`, Chess960 perft and castling notation; input validation (`go` values, FEN placement and legality, castling rights, move text) | `test_uci_compliance.py` |
| Real-clock games with pondering on/off, increment and `movestogo` controls: no time loss, illegal move or protocol error | `tools/gui_games.py` (a GUI-style referee: fastchess does not ponder) |
| No crash, hang or out-of-bounds access on arbitrary JSON and command scripts; JSON reader invariants (error offset in range, depth limit, unique keys, exact integers) | `fuzz/` (libFuzzer + ASan/UBSan in CI; standalone driver with `_GLIBCXX_ASSERTIONS` on MinGW) |
| No memory error or undefined behaviour in the functional suite | CI job `sanitizers` (pytest `-m "not slow and not timing"` against an ASan/UBSan engine) |
| Elo/score conversion, pentanomial statistics, LLR and bounds, gauntlet fit, PGN pairing, bench guard | `test_match_tools.py` |
| `replay` (SAN/UCI, annotations, castling incl. Chess960, promotion, en passant, outcomes, errors leave the position unchanged), PGN parse/write round trip on fastchess games, comments/NAGs/variations, coached export | `test_pgn.py` |
| Tuning dataset: labels, FEN key, line format, seeded sampling, quiet plies only, skipped plies, unfinished and illegal games | `test_dataset.py` |
| Evaluation parameters: groups and defaults, linear model of `eval_coeffs` within 8 cp on 50 positions, mirrored coefficients, each group moves `total` by count·Δ, caches cleared on change, bad values rejected | `test_eval_params.py` |
| Tuner: sigmoid, tapered linear model, analytic gradient vs finite differences, K fit, recovery of known parameters, engine coefficients within 8 cp, defaults file round trip and consistency with the engine | `test_tune.py` |
| Search feature switches: every pruning prunes at a fixed depth, SE only from depth 8, no null move without pieces, tactics under every switch set, bench independent of the option, state cleared on change | `test_search_features.py` |
| Game report: accuracy formula, counts, ACPL, key moments and their move numbers, summaries in both languages, PGN tags, report of a coached game | `test_report.py` |
| `regence-coach`: every game coached, report tags and summary comment, one side to stdout, exit codes | `test_cli.py` |
| Coach metrics (§11): verdict groups, main cause, the three metrics, puzzle sampling, golden-set pin, baseline gate, results independent of the number of engine processes | `test_coachbench.py` |
| `docs/GUIDE.md` mentions every UCI option, `tools.match` subcommand, pytest marker, test file, CMake option and CI job | `test_docs.py` |

**Soak protocol** (`test_stress.py`): one engine with `Hash` = 1 MB (so the table is fully touched during warm-up and cannot mask a leak), a mixed command cycle (`go depth/nodes`, `analyse`, `analyze_move`, `eval_json`, `set_personality`, `position … moves`, `see`), **10,000 searches** in total. RSS (resident set / Windows working set, via `psutil`) is sampled every 500 searches; the baseline is the maximum of the samples taken during the first 2,000 searches (warm-up), and every later sample must be ≤ 1.05 × baseline. The engine's `allocs` count is reported alongside.

**Aggression metric** (Tal vs Petrosian test): pressure that a chosen move *m* puts on the opponent, $A(m) = U_{opp} + 10\cdot(\text{threatened}_{opp} + \text{hanging}_{opp}) + 40\cdot[m \text{ gives check}]$, read from the opponent's features in the neutral `eval_json` of the position after *m* (`king_attack_units`, `threatened_pieces`, `hanging_pieces`). Captures earn nothing: winning material is not aggression. The test requires Tal's mean to be higher **and** Tal to be ahead in more positions than behind, so a single position cannot decide it.

## 9. Strength measurement (`tools/`)

Playing strength is measured only by games. Node counts and `bench` say whether two builds search *the same* tree, never which one plays better.

### 9.1 Components

| Piece | Role | Pin |
|---|---|---|
| `fastchess` (Disservin, MIT) | plays the games, runs the SPRT, writes PGN | release tag + SHA-256 of the downloaded archive (`tools/pins.py`) |
| Opening books from official-stockfish/books (CC0): `UHO_Lichess_4852_v1.epd` for SPRT, `noob_3moves.epd` (balanced) for gauntlets | every opening is played twice with colours reversed (a *game pair*); EPD books make every game carry a `[FEN]` tag, which identifies its pair | repository commit + SHA-256 of each archive |
| Anchor engines (§9.5) | opponents with published CCRL Blitz ratings | source commit SHA of each tag; built locally from source |
| `tools/sprt.py` | statistics written from scratch: Elo, confidence intervals, LLR, gauntlet fit | — |
| `tools/build.py` | builds any git ref of Regence with `REGENCE_PORTABLE=ON` in its own worktree and checks its `bench` | — |
| `tools/match.py` | command line: `sprt`, `gauntlet`, `verify` | — |
| `tools/campaign.py` | unattended list of SPRTs on another machine (§9.6) | campaign file pins commits, benches and binary SHA-256 |

Downloads and builds live in `.cache/` (git-ignored). Every downloaded file is checked against its pinned SHA-256 before use; a mismatch aborts.

### 9.2 Build pairs and the bench guard

`tools/build.py <ref>` resolves `<ref>` to a commit, checks it out into `.cache/worktrees/<sha>` (`git worktree add --detach`), configures `-G Ninja -DCMAKE_BUILD_TYPE=Release -DREGENCE_PORTABLE=ON`, builds, and copies the binary to `.cache/engines/regence-<sha12>[.exe]`. Both sides of a test are therefore built by the same script with the same flags; the developer's `build/` (with `-march=native`) is never used for games.

**Bench guard.** After building, the tool runs `bench` (depth 10) and compares the node count with the *expected* value: the last line of the form `Bench: <n>` in the commit message, or `--expect-bench <n>` given explicitly. A missing expectation or a mismatch aborts the match. Commits that change search or evaluation therefore end their message with `Bench: <n>` (CLAUDE.md §5).

### 9.3 SPRT protocol

| Setting | STC | LTC |
|---|---|---|
| Time control | 8 s + 0.08 s | 40 s + 0.4 s |
| Engine options | `Hash=16`, one thread; per side `--dev-option`/`--base-option NAME=VALUE` (e.g. `SyzygyPath` for a tablebase test, `Threads=4` for a Lazy SMP scaling test with concurrency × threads ≤ physical cores, recorded in `summary.json`) | `Hash=64`, one thread |
| Book | `UHO_Lichess_4852_v1.epd` (unbalanced openings: fewer draws, so fewer games per decision; pairs cancel the colour bias), random order, fixed seed | same |
| Adjudication | fishtest rules: resign after 3 consecutive moves with both engines reporting ≥ 600 cp for the same side; draw from move 34 after 8 consecutive moves within ±20 cp | same |

Hypotheses are in **logistic Elo**: *gainers* test `[elo0, elo1] = [0, 5]`, *non-regressions* (simplifications, refactors that change `bench`) test `[-5, 0]`. α = β = 0.05, so the LLR bounds are $\ln\frac{\beta}{1-\alpha} = -2.944$ and $\ln\frac{1-\beta}{\alpha} = 2.944$. A change is accepted after passing STC and then LTC; a non-functional change (same `bench`) needs no test.

**Statistics** (`tools/sprt.py`, computed from the PGN independently of fastchess). Games are paired by their `[FEN]` tag (two games from the same opening with colours reversed; repeated openings are paired in round order); a game without the tag started from the initial position (PGN standard), so `startpos` gauntlets pair all their games as repeats of that one opening, in round order; an incomplete pair (an interrupted run) is reported and left out. Game pairs are the sampling unit, since the two games of a pair share an opening and are correlated. A pair scores $x \in \{0, \tfrac14, \tfrac12, \tfrac34, 1\}$ (points out of 2, halved); with $N$ pairs, $\bar x$ is the mean and $\hat\sigma^2$ the variance of $x$ (the *pentanomial* model).

- Expected score of an Elo difference: $s(e) = 1/(1 + 10^{-e/400})$; its inverse $e(s) = -400\log_{10}(1/s - 1)$.
- Elo estimate $e(\bar x)$; 95 % interval $e(\bar x \pm 1.96\,\hat\sigma/\sqrt N)$.
- Log-likelihood ratio (normal approximation of the generalised SPRT): $\mathrm{LLR} = \dfrac{N\,(s_1 - s_0)\,(2\bar x - s_0 - s_1)}{2\,\hat\sigma^2}$ with $s_k = s(\text{elo}_k)$.
- `verify` recomputes W/D/L, the pentanomial counts, the Elo interval and the LLR from the PGN and fails if the verdict (H1 accepted, H0 accepted, or undecided) differs from fastchess's. The two LLR values are not required to be identical, since fastchess uses an exact maximum-likelihood form.

### 9.4 Gauntlet and absolute rating

Regence plays every anchor in one fastchess gauntlet at **10 s + 0.1 s** (`Hash=16`, one thread, same adjudication) from the balanced `noob_3moves.epd`, closer to the balanced books of rating lists. For anchor $i$ with rating $r_i \pm u_i$, $N_i$ pairs, mean pair score $\bar x_i$ and variance $\hat\sigma_i^2$, the rating $R$ solves

$$\sum_i w_i\, s'(R - r_i)\,\bigl(\bar x_i - s(R - r_i)\bigr) = 0,\qquad w_i = N_i/\hat\sigma_i^2,$$

(weighted least squares in score space, the normal approximation of the maximum-likelihood fit; $\hat\sigma_i^2$ is floored at $1/64$, the variance of a pair sample split evenly between $\tfrac12$ and $\tfrac34$, so a small one-sided sample cannot dominate), found by bisection on $[r_{\min} - 800,\ r_{\max} + 800]$. Uncertainty: statistical $\sigma_{\text{stat}} = \bigl(\sum_i w_i s_i'^2\bigr)^{-1/2}$; anchor $\sigma_{\text{anchor}} = \sqrt{\sum_i (\partial R/\partial r_i\, u_i)^2}$ with $\partial R/\partial r_i = w_i s_i'^2 / \sum_j w_j s_j'^2$; reported total $\sqrt{\sigma_{\text{stat}}^2 + \sigma_{\text{anchor}}^2}$, as a 95 % interval ($\pm 1.96\,\sigma$).

Anchors where Regence scores outside $[0.1, 0.9]$ carry little information; they are kept in the fit but flagged. **Caveats** (stated wherever the rating is quoted): CCRL Blitz is played at 2'+1" on CCRL hardware, the gauntlet at a shorter time control on this machine; anchor errors within one engine family are correlated, so $\sigma_{\text{anchor}}$ is a lower bound.

### 9.5 Anchors

Several versions of **Stash** (Morgan Houppin, GPL-3.0; only the compiled binaries are used as opponents, no code is read or copied), with CCRL Blitz (404) ratings as of 2026-11-18:

| Tag | CCRL Blitz | ± |
|---|---|---|
| `v14` | 2058 | 20 |
| `v17.0` | 2296 | 19 |
| `v19.0` | 2472 | 18 |
| `v21.0` | 2713 | 14 |
| `v25.0` | 2932 | 18 |

A first 8-game probe scored 7.5/8 against `v12` (1882) and `v14`, so `v12` was replaced by `v25.0` to bracket Regence from above. The list's ± is used as one standard deviation, which is conservative if it is a 95 % margin. Anchors are compiled from their pinned commits with the host `gcc` (`-O3`, SSE3 + POPCNT, the generic configuration of their own build files), one thread.

### 9.6 Campaigns (unattended SPRTs)

Multi-hour SPRTs run on a machine nobody else needs, from one command: `uv run python -m tools.campaign run`.

- **Campaign file** `tools/campaigns/<name>.json` (pydantic, `extra="forbid"`): `engines` maps full commit SHAs to
  their `bench` and, optionally, the SHA-256 of a prebuilt Windows binary; `jobs` lists SPRTs (`id`, `title`, `base`,
  `dev`, `bounds` gainer|nonreg, `tc`, `dev_options`/`base_options` as `NAME=VALUE`, `max_games`). The placeholder
  `{syzygy}` in an option stands for the tablebase directory and `{repo}` for the root of the clone that runs the
  campaign (e.g. `BookFile={repo}/regence_sdk/books/human.rgbook`). A campaign's `files` maps repository paths to
  their SHA-256; `run` checks them before the first game and stops on a mismatch, so a job never reads a file other
  than the one it was prepared with. A gauntlet job's `openings` is `book` (default: the SPRT opening book) or
  `startpos` (every game from the initial position, for bots that open from the human book). Drafts that wait for
  a decision live in `tools/campaigns/drafts/` (not played; `prepare` turns one into a campaign). Without `--campaign`, `run` plays every campaign in name order (a campaign whose jobs are all done is skipped), so a new campaign file never leaves an older one unfinished.
- **Engines**: binaries come from the orphan branch `sprt-engines` (`regence-<sha12>.exe`, built with
  `REGENCE_PORTABLE=ON`), are checked against the pinned SHA-256 and then against their `bench`; a missing binary is
  built from source (§9.2).
- **Chunks**: each job plays chunks of 200 game pairs, each a separate fastchess run without `-sprt`, with opening
  seed `20261118 + chunk index`. A run that is interrupted keeps the complete pairs of its last chunk; the next run
  starts a new chunk. Pairs never span chunks (`tools/pgn.py` pairs games by `[FEN]` within one PGN).
- **Verdict**: after every chunk, `tools/sprt.py` computes the pentanomial LLR over all pairs of the job with the
  bounds of §9.3. The job ends at H0/H1, or at `max_games` (default 80,000) with the verdict `inconclusive`.
  Checking only at chunk ends makes the test slightly more conservative than a game-by-game SPRT.
- **Gauntlet jobs** (`"kind": "gauntlet"`; SPRT jobs have `"kind": "sprt"`, the default): `engine` (a commit of
  `engines`), its UCI `options` (e.g. `BotMode=true`, `TargetElo=1600` for bot calibration), `anchors` (names from
  §9.5; empty = all) and `pairs` per anchor (default 200). It plays the gauntlet of §9.4 (`10+0.1`, `noob_3moves`,
  the engine named `regence`) in chunks of `max(1, chunk_rounds / anchors)` rounds, each round one colour-reversed
  pair against every anchor, until every anchor has `pairs` complete pairs; the rating is fitted after every chunk
  over all pairs (`tools.sprt.fit_rating`). Anchor binaries come from the engines branch as `anchor-<name>.exe`
  when the campaign pins them in `anchors` (`{"stash-17": {"win32_sha256": …}}`), otherwise they are built from
  their pinned sources with the host C compiler (§9.5).
- **Results**: committed and pushed to the branch `sprt-results` after every chunk: `<campaign>/status.json`, and at
  the end of a job `<job>.json` plus `<job>.pgn.gz`. A failed push is a warning; everything stays in
  `.cache/campaigns/<campaign>/`.
- **Tablebases** for `{syzygy}`: the 290 Syzygy files of 3–5 pieces from Lichess, pinned by size and SHA-256 in
  `tools/syzygy_345.json`, unless `--syzygy DIR` is given.
- **Reading results**: `uv run python -m tools.campaign results` fetches the results branch and prints one line per
  job of every published `status.json` (verdict or state, games, LLR and Elo with its 95 % interval; rating and
  pairs per anchor for gauntlets).
- **Preparing a campaign** (on the development machine): `uv run python -m tools.campaign prepare DRAFT.json
  [--push]`. The draft is a campaign file whose jobs name commits by any git ref (branch, tag, short SHA) and
  has no `engines`; an engine's expected bench comes from the `Bench:` line of its commit message or from the
  draft's `benches` map (ref → bench). Every ref is resolved to its full SHA, built with `tools.build`
  (`REGENCE_PORTABLE=ON`, bench checked), its binary's SHA-256 recorded, and `tools/campaigns/<name>.json`
  written (`engines_branch` defaults to `sprt-engines`, `results_branch` to `sprt-results`). A job that turns
  bot mode on (`BotMode=true` or `UCI_LimitStrength=true` in its options) is refused when its effective
  `Temperature` is 0 (the option's value, or else the default the built engine declares to `uci`): such a bot
  plays the best move at every `TargetElo` (§5.3), so its games measure nothing (the 2026-12-18 calibration
  campaign). Binaries the engines branch does not hold yet are committed to it in a temporary worktree; `--push`
  also pushes that branch. The campaign file itself is committed by the developer like any other change.
- The runner is tied to fastchess like `tools.match` (kill-on-close job / parent-death signal) and keeps Windows
  awake (`SetThreadExecutionState`) while it runs.

## 10. Evaluation tuning (M10)

### 10.1 Dataset (`tools/dataset.py`)

`uv run python -m tools.dataset build [--pgn GLOB ...] [--out FILE] [--per-game N] [--skip-plies K] [--seed S]`
turns finished games into labelled positions for a Texel-style tuner.

- **Sources**: PGN files, plain or `.gz` (default: every `games.pgn` of `.cache/matches/` and `.cache/campaigns/`;
  the `<job>.pgn.gz` files of the results branch can be passed with `--pgn`), read with
  `regence_sdk.pgn` and replayed with `replay quiet` (§6.2). Games without a result (`*`) and games with a move the
  engine rejects are counted and skipped.
- **Candidates**: the positions after ply `K + 1` onwards (default `K` = 8; SPRT games already start from book
  positions) that are `quiet`: not in check, and the neutral quiescence search finds no capture better than
  standing pat. The final position of a mate or stalemate is never quiet or has no moves, so it is not used.
- **Sampling**: at most `N` positions per game (default 10), drawn without replacement with
  `random.Random(f"{S}:{file}:{game index}")`, so the dataset depends only on the files, their order and `S`.
  Positions are deduplicated by the first four FEN fields (the first occurrence wins).
- **Label**: the game result for White, 1.0 / 0.5 / 0.0.
- **Format**: one position per line, `<FEN> | <label>`, in the order of files, games and plies; next to it
  `<out stem>.json` with the counts (`files`, `games`, `unfinished`, `illegal`, `candidates`, `positions`,
  `duplicates`, `labels` {"1.0","0.5","0.0"}).

### 10.2 Evaluation parameters (`eval_params`, `eval_coeffs`)

Every constant the tuner may change is one `Score` {mg, eg} in a flat vector `EvalParams::v`
(`core/include/eval_params.hpp`). Each `Evaluator` instance holds its own copy and each `Searcher` owns one evaluator, so engines with different parameters can live in one process and search concurrently (checked by the C++ self-test `regence_selftest`, `tests/test_cpp_selftest.py`); `eval_params set`/`reset` changes the engine's copy and clears its TT, histories and pawn cache. The defaults are the
hand-set values, so `bench` and every `EvalTrace` stay identical. Groups, in index order:

| Group | Size | Coefficient (count for White minus count for Black) |
|---|---|---|
| `material` | 5 | pieces of each type, pawn … queen |
| `psqt_pawn` … `psqt_king` | 6 × 64 | the piece on that table square (index `sq ^ 56` for White, `sq` for Black, a8 = 0) |
| `bishop_pair` | 1 | 1 per side with two or more bishops |
| `doubled`, `isolated`, `backward` | 1 each | doubled pawns beyond the first per file; isolated; backward pawns |
| `connected`, `passed` | 8 each | connected / passed pawns by relative rank |
| `mobility` | 4 | Σ (mobility − baseline) of the knights, bishops, rooks, queens (baselines 4, 6, 7, 13 stay fixed) |
| `king_shield`, `king_missing_shield`, `king_semiopen_file`, `king_open_file` | 1 each | per file next to and on the king's file |
| `threat_by_pawn`, `threat_minor_on_major`, `threat_rook_on_queen`, `hanging_piece`, `hanging_pawn` | 1 each | as in §3 (credited to the attacking side) |
| `space` | 1 | the space count |
| `knight_outpost`, `bishop_outpost`, `rook_open_file`, `rook_semiopen_file`, `rook_seventh` | 1 each | as in §3 |
| `tempo` | 1 | +1 White to move, −1 Black to move |

Not tunable (they enter the evaluation non-linearly or index other tables): king-danger units and their
quadratic scaling, mobility baselines, phase increments, SEE values.

- `eval_params` → `eval_params {"groups":[{"name":n,"offset":o,"size":s},...],"mg":[...],"eg":[...]}`, the active
  values.
- `eval_params set <index> <mg> <eg>` changes one entry (integers, |value| ≤ 10,000) and `eval_params reset`
  restores the defaults; both answer like `eval_params` and clear the transposition table, the histories and the
  pawn cache, so no search reuses scores of other parameters. A bad index or value is an `error` and changes
  nothing. Tuning and test command: a fresh engine always starts from the defaults (and `bench` from them).
- `eval_coeffs` → `eval_coeffs {"phase":p,"total":t,"fixed":{"mg":m,"eg":e},"coeffs":[[index,count],...]}` for the
  current position: `total` is the neutral White-POV evaluation (`eval_json`'s `total`), `coeffs` the non-zero
  counts in index order, `fixed` the non-tunable king-danger part (White minus Black, untapered). With the active
  values θ: `mg = Σ count·θ.mg + fixed.mg`, `eg = Σ count·θ.eg + fixed.eg`, and
  `(mg·p + eg·(24 − p)) / 24` equals `total` up to the per-term truncation of `taper` (|error| < 8, one term
  per domain). Mirroring a position negates every count and `fixed`.

### 10.3 Tuner (`tools/tune.py`)

Texel's method, written from scratch: minimise the mean squared error between the game result *R* (for White) and
the expected score of the evaluation, σ(e) = 1 / (1 + 10^(−K·e/400)), over the quiet positions of §10.1.

- `uv run python -m tools.tune coeffs [--dataset FILE] [--out FILE]` asks the engine for `eval_coeffs` (§10.2)
  of every dataset position and stores them in a NumPy `.npz` (sparse rows: `indptr`, `index`, `count`; per
  position `phase`, `fixed_mg`, `fixed_eg`, `total`, `result`, and `holdout` = CRC-32 of the FEN mod 10 == 0,
  i.e. about 10 % kept out of the fit). Default: `.cache/dataset/coeffs.npz`.
- `uv run python -m tools.tune fit [--coeffs FILE] [--epochs N] [--lr X] [--out FILE]`:
  1. *e*(θ) = (MG·p + EG·(24 − p)) / 24 with MG = Σ count·θ.mg + fixed.mg (EG likewise): the linear model of
     §10.2, without the per-term truncation.
  2. *K* is fitted first on the training positions with the starting parameters (golden-section search on
     [0.1, 3] for the minimum of the error) and then kept fixed, so the scale of the evaluation stays put.
  3. Full-batch Adam (β₁ = 0.9, β₂ = 0.999, default 2,000 epochs, learning rate 1 cp) on all mg and eg values at
     once; the gradient is exact (analytic). The king's material is not a parameter.
     `--l2 λ` adds λ·Σ(θ − θ₀)² to the error (θ₀ = the starting values): a parameter seen in few positions
     then stays near its start instead of absorbing the noise of those positions.
  4. The result is rounded to integers. The output JSON holds `mg`, `eg`, `K`, the training and hold-out
     errors before and after (after rounding), and the number of positions. Default: `.cache/dataset/tuned.json`.
- A tuned set is applied by writing it as the defaults (§10.4) and is accepted only with an SPRT (§9.3).

### 10.4 Defaults file (`core/src/eval_params_default.inc`)

The default values of all 429 parameters live in one generated file, `core/src/eval_params_default.inc`: the
initialiser of `EvalParams::v`, one `{mg, eg}` per entry, a comment with the group name before each group, and the
PSQT groups as 8 entries per line from a8 to h1. `uv run python -m tools.tune apply [--params FILE]` writes it from
a tuner result (or any JSON with `mg` and `eg`); `tools.tune apply --from-engine` writes the values of the built
engine. The file is the only source of these numbers: the evaluator has no other copy, and a test checks that
the built engine reports exactly the values in the file and that the file is in its canonical form.

## 11. Coaching quality (M15)

The coach is measured like the engine's strength: by a fixed set of positions and a few numbers that every
search or evaluation change reports, next to its `Bench:` line. Tool: `tools/coachbench.py`.

### 11.1 Golden set (`tests/data/coach_golden.json`)

One JSON file: `{"version": 1, "created": date, "engine": "<commit>", "sources": {...}, "positions": [...]}`.
Each position is `{"id", "source", "fen", "move", "themes", "rating", "reference"}`: the position, the move to
judge (UCI), the source's tags and the mover's rating where known, and the reference verdict
`{"depth", "classification", "verdict", "cause", "motif", "delta_cp", "best_move"}` (§11.2). Sources:

- **`puzzle`**: the Lichess puzzle database (`lichess_db_puzzle.csv.zst`, CC0). The judged move is the first move
  of the puzzle's `Moves`: the move a player made in a real game that allowed the tactic; `themes` are the
  puzzle's themes. Rows are read in file order (puzzle ids are random) and kept when the rating is within
  800–2400, `Popularity` ≥ 50 and `NbPlays` ≥ 100; a row counts for the listed theme it has with the fewest
  positions so far (ties: list order) until every theme has its quota. Default list (25 each): `hangingPiece`,
  `fork`, `pin`, `skewer`, `discoveredAttack`, `deflection`, `attraction`, `trappedPiece`, `backRankMate`,
  `mateIn1`, `mateIn2`, `doubleCheck`. Only the needed head of the file is downloaded; the set records the URL,
  the file's `Last-Modified` and the puzzle ids (permanent on Lichess).
- **`fixture`**: the positions of `tests/test_coach_explanations.py`.
- **`game`**: human moves from rated Lichess games (CC0), a `tools.humanlike sample` file. Kept: quiet positional
  mistakes (reference verdict inaccuracy or mistake, motif positional, no mate; a depth-12 pre-filter saves time)
  and, so that agreement also rewards calling a good move good, moves with the reference verdict good. Default
  quotas 150 and 50, in file order.

The reference is `analyze_move` at depth 20 with MultiPV 3, `Hash` 64 MB, after `ucinewgame`, interpreted by
`CoachInterpreter`. Each search is capped at 60 s (`movetime`): a few check-heavy positions with queens need
minutes for depth 20. `reference.depth` is the depth reached; at least 16, and 20 for at least 95 % of the set. The set is built once (`tools.coachbench build`), committed, and changed only on purpose;
`tests/test_coachbench.py` pins its SHA-256.

### 11.2 Verdicts, causes and the three metrics

Every analysis in a measurement is `analyze_move` with MultiPV 3, `Hash` 16 MB, after `ucinewgame` (so a result
does not depend on the order of the positions or on how they are split across engine processes).

- **Verdict**: the classification folded into four groups: `blunder`, `mistake`, `inaccuracy`, and `good`
  (best, excellent and good).
- **Main cause**: `none` when the verdict is `good` or the coach gives no insight; otherwise the term of the first
  insight (`mate` or a `delta_trace` domain, §7).

Metrics, in percent of the positions they apply to:

- **Stability** S: the verdict and the main cause are identical at depths 12, 14 and 16. All positions.
- **Faithfulness** F: the main cause explains at least half of the loss, `−delta_trace[cause] ≥ 0.5 · delta_cp`,
  at depth 12. Positions whose verdict at depth 12 is not `good`, with a domain as main cause and no mate in the
  best or played line.
- **Agreement** A: the verdict at depth 12 (the coach's default, `COACH_DEPTH` in `regence_sdk.coach_interpreter`)
  equals the reference verdict. All positions.

The coach's default depth is 12 (TODOME 11, 2026-11-28): at depth 10 the verdict agreed with the depth-20
reference in 77.9 % of the golden set, at 12 in 88.8 % (games 67.5 → 88 %), for about 3.5 times the time per move
(median 77 → 258 ms). Until then the metrics were measured at depths 8, 10 and 12 with the coach at 10.

`tools.coachbench run` prints `Explain: stability S %, faithfulness F %, agreement A % (N positions)` (one
decimal) and writes the per-position results (verdict, classification, cause, `delta_cp` and the cause's
`delta_trace` value per depth) with the metrics.

### 11.3 Baseline and gate

`tests/data/coachbench_baseline.json` holds the results of `master` and the SHA-256 of the golden set it was
measured on. `tools.coachbench run --check <baseline>` fails (exit 1) when a metric is more than 2.0 points below
the baseline or the golden set differs from the baseline's, and names the positions whose verdict or cause
changed. A commit that changes search or evaluation re-measures the whole set (`--write-baseline`, about 16 minutes on
4 engines), commits the new baseline and adds the `Explain:` line under `Bench:` in its message.
`tools.coachbench compare A B` gives the share of positions whose verdict and cause at the coach's depth agree
between two result files (two builds).

**The CI subset.** CI runs the gate on `--subset ci` (Linux job, about 3 minutes): every fixture and every fifth
puzzle and game position in file order (`CI_EVERY = 5`), 107 of the 507. Every analysis starts after `ucinewgame`,
so a position's results do not depend on the others: the subset is compared with the same positions of the full
baseline (`restrict`: their results and their metrics recomputed), and no second baseline exists. A subset run
cannot be written as the baseline (exit 2).

### 11.4 Motif accuracy (M16, `tools/motifbench.py`)

`tests/data/motif_puzzles.json` holds the first 3,000 puzzles of the Lichess puzzle database (CC0) that pass the
filter of §11.1 (rating 800–2400, popularity ≥ 50, plays ≥ 100), in file order, with **all** their themes and the
whole line (the opponent's move that allowed the tactic, then the solution). `tools.motifbench run` sends each line
to `motifs` (§6.7) and compares, per motif, the puzzles where a motif appears at one of the solver's plies (odd
plies) with the puzzles tagged with its Lichess theme (`hangingPiece`, `fork`, `pin`, `skewer`, `discoveredAttack`,
`discoveredCheck`, `doubleCheck`, `capturingDefender`, `deflection`, `attraction`, `trappedPiece`, `mate`,
`backRankMate`, `smotheredMate`, `intermezzo`, `xRayAttack`; `overloaded_defender` has no theme of its own,
Lichess tags it `deflection` or `attraction`, so it is measured against either of them): **recall** = both / tagged, **precision** = both / found. The puzzle's own solution
is used, not the engine's line, so the numbers measure the detector alone; no search is run.

Lichess's tags come from its own detector and are incomplete: a line that ends in a classic back-rank mate is often
tagged only `mate`, an exchange that removes a defender only `advantage`. Precision against them is therefore a lower
bound, and a motif is judged by reading its false positives, not by the number alone.
`tests/data/motifbench_baseline.json` holds the numbers of `master`; `tests/test_motifbench.py` fails when they
change, so a change of a rule is always deliberate (re-run with `--write-baseline`). Measured 2026-11-28 (`fork` after
its take-back rule, before it 76.7 % / 84.9 %, and on the first 13,000 puzzles 77.9 / 85.7 % → 85.5 / 91.0 %;
`discovered_attack` once exploited, before it 71.5 % / 61.8 %; `pin` without "the pin still stands", before it
57.1 % / 58.6 %):

| Motif | Lichess theme | Tagged | Found | Recall | Precision |
|---|---|---|---|---|---|
| `hanging_piece` | `hangingPiece` | 96 | 77 | 67.7 % | 84.4 % |
| `fork` | `fork` | 434 | 400 | 82.9 % | 90.0 % |
| `pin` | `pin` | 191 | 143 | 54.5 % | 72.7 % |
| `skewer` | `skewer` | 79 | 108 | 97.5 % | 71.3 % |
| `discovered_attack` | `discoveredAttack` | 165 | 112 | 63.6 % | 93.8 % |
| `discovered_check` | `discoveredCheck` | 57 | 59 | 84.2 % | 81.4 % |
| `double_check` | `doubleCheck` | 21 | 21 | 100.0 % | 100.0 % |
| `removal_of_defender` | `capturingDefender` | 12 | 13 | 75.0 % | 69.2 % |
| `deflection` | `deflection` | 145 | 140 | 66.2 % | 68.6 % |
| `attraction` | `attraction` | 107 | 105 | 73.8 % | 75.2 % |
| `trapped_piece` | `trappedPiece` | 33 | 51 | 87.9 % | 56.9 % |
| `mate` | `mate` | 862 | 864 | 100.0 % | 99.8 % |
| `back_rank_mate` | `backRankMate` | 40 | 72 | 100.0 % | 55.6 % |
| `smothered_mate` | `smotheredMate` | 19 | 19 | 100.0 % | 100.0 % |
| `intermezzo` | `intermezzo` | 33 | 35 | 81.8 % | 77.1 % |
| `x_ray` | `xRayAttack` | 7 | 7 | 100.0 % | 100.0 % |
| `overloaded_defender` | `deflection+attraction` | 246 | 10 | 4.1 % | 100.0 % |

The four motifs added or sharpened last have few tagged puzzles among these 3,000, so they were tuned and are
judged on the first 100,000 puzzles of the same filter (`tools.motifbench build --count 100000 -o FILE`, then
`run --set FILE`; about 6 s): `removal_of_defender` 57.6 / 25.3 % → **51.9 / 60.3 %** (no capture with check,
no king collecting the defender, no pawn as the defender; leaving out recaptures as well gave 46.2 / 64.1 %,
and Lichess tags many of them), `intermezzo` 93.3 / 40.1 % → **80.7 / 70.9 %** (only as S's first move: 18 %
precision deeper in a line; only with a legal take-back and the take-back at S's next move: 0 % otherwise;
not a quiet check that E takes), `x_ray` **98.5 / 99.5 %**, `overloaded_defender` **5.1 / 89.5 %** against
`deflection` or `attraction` (a narrow motif by design; with plain trades counted 13.9 % precision). All
other motifs on these 100,000: hanging piece 73.0 / 85.2 %, fork 85.4 / 90.4 %, pin 50.4 / 73.1 %, skewer
95.3 / 76.5 %, discovered attack 64.5 / 91.8 %, discovered check 89.1 / 90.5 %, double check 100 / 99.5 %,
deflection 65.4 / 67.1 %, attraction 73.4 / 86.4 %, trapped piece 82.1 / 49.6 %, mate 100 / 99.6 %,
back-rank mate 100 / 59.2 %, smothered mate 100 / 100 %.

Through `analyze_move` at depth 10 on puzzles 3,001–23,000 (`run --analyze-depth 10 --set FILE`, 3.7 min), recall /
precision of the played line, then of what the coach names: `intermezzo` 78.8 / 65.5 → 35.4 / 82.9 %, `x_ray`
85.9 / 84.0 → 38.0 / 94.6 %, `overloaded_defender` 5.5 / 80.2 → 4.7 / 84.0 %, `removal_of_defender` 47.8 / 18.4 →
38.4 / 40.1 % (so it is not named, §7); for comparison `pin` 55.6 / 59.7 → 34.5 / 65.9 %, `deflection` 65.4 / 50.5
→ 36.8 / 57.6 %, `trapped_piece` 64.5 / 36.7 → 53.6 / 52.6 %.
