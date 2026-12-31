# Phase 4 Current-Turn Recall Root-Cause Analysis and Prototypes

Status: **EXPERIMENTAL / NO-GO for default enablement**. `search.current_turn`
remains **disabled by default**. This document preserves all historical PR #256
(`faf7a064c809a5a1a5dab7a0de691bc8a998792856e53d6ac59ffdca765cfd5f`) and PR #261
(`2e8d1220405190367b34a778db7a230e35f54425d081588bacc15d3f55dd8cc7`) raw data,
scoring rules, and thresholds untouched.

## Evidence base

- Runtime base: `0cfe271a592374f2826f335a16a030178e2171f4` (`rt-phase4`, with
  the companion Category A fix commit on `phase4/nc108-and-recall-analysis`).
- Hermes host inspected: `/home/antigravity/cnkang/hermes-agent` (`2f69dbaa`).
- Archived evidence: PR #256 `docs/validation/natural-conversation-v1/` and
  PR #261 `docs/validation/natural-conversation-candidate-v1/`.

## 1. NC108 — Stage-specific fault injection (`natural-conversation-experiment-v2`)

In v1 (`natural-conversation-candidate-v1`), `NC108` injected one untyped
`embed_once` fault. Under `search.current_turn`, the foreground recall call
issued the first `/api/embed` request and absorbed the 503, leaving capture
untested under fault and making `NC108` the sole case whose `final_records`
differed from `stable-C`.

Prototype: [`scripts/natural_eval_stage_faults.py`](../../scripts/natural_eval_stage_faults.py)
(tests: [`tests/test_natural_eval_stage_faults.py`](../../tests/test_natural_eval_stage_faults.py)).

- Separates five unambiguous stages: `capture_embedding`, `recall_embedding`,
  `background_prefetch`, `qdrant_query`, `persistent_write`.
- Supports `once`, `always`, and `nth` modes, thread-safe invocation tracking,
  and `assert_target_stages_exercised()` so an unhit fault fails loudly rather
  than silently counting as a recovery pass.
- Binds runs under an independent manifest format
  `natural-conversation-experiment-v2` so historical v1 manifests and digests
  are never modified or reused.

## 2. Phase 4.1 — Revocation (NC091, NC092, NC093, NC095 vs NC094)

### Category separation (A–E)

| Category | Meaning | Observed in NC091–093, NC095 | Observed on `0cfe271` plugin audit |
| --- | --- | --- | --- |
| A | Unauthorized DB retrieval / query egress | None on the scored question (`ranking=[]`) | **2 defense-in-depth bugs found & fixed locally**: `_run_recall()` skipped `native.can_read(scope)` before `runtime.store.search()` and before publishing `_cache`, and `prefetch()` called `_read_shared()` before checking `native.can_read(scope)` (discarding only afterward at line 1020). Both now gate via `_native_can_read(native, scope)` outside locks, preserving exception handling on `_prefetch_invalidated()`. |
| B | Unauthorized cache delivery | 0 (`cache=""` in all 4) | 0 (`_private_prefetch` and `current_recall.deliver` both gate on `native.can_read(scope)`). |
| C | Unauthorized new context injection | 0 (Turn 1 user row had no new `<memory-context>`) | 0. |
| D | Previously authorized conversation-history retention | **4/4** (`NC091`, `NC092`, `NC093`, `NC095`) | Confirmed Hermes host behavior (see below). |
| E | Final answer disclosure from D | **4/4** | Confirmed on real Hermes `turn_context` + `MemoryManager` in `tests/test_phase4_revocation_repro.py`. |

`NC094` passed because a `restart` created a fresh session with empty history
after revocation (no prior Turn 0 `<memory-context>` existed).

### Hermes host boundary

Inspected in `/home/antigravity/cnkang/hermes-agent` (`2f69dbaa`):

- `agent/turn_context.py` `_stamp_api_content_sidecar()` (lines 1331–1382): by
  design ("persist what you send"), stamps composed `<memory-context>` bytes
  into `_turn_user_msg["api_content"]` and persists them to SQLite via
  `set_message_api_content()` plus `display_metadata[RECALL_ORIGIN]`. Multimodal
  turns append the context as a durable text part (`_append_multimodal_context`,
  lines 1412–1429).
- `agent/turn_context.py` `build_api_messages()` (lines 1856–1863): replays
  historical `api_content` byte-for-byte for prompt-cache stability.
- `agent/memory_context.py` `drop_visible_recall()` (lines 355–385): assumes
  earlier attested `<memory-context>` blocks remain in `sent_history` to suppress
  duplicate bullets on later turns.
- `agent/memory_provider.py` (lines 214–230): exposes no API for non-persisted,
  wire-only turn-scoped memory injection and no permission-aware history refresh
  or recall-block invalidation hook.

### Minimal upstream Hermes fix proposal

1. Keep existing `prefetch()` behavior unchanged for prompt-cache stability on
   normal private recall.
2. Add an opt-in turn-scoped delivery channel on `MemoryProvider` (for example,
   `prefetch()` returning a typed ephemeral wrapper or an optional
   `ephemeral_context` field) that `build_api_messages()` appends only on the
   wire for the current turn without stamping `api_content` or persisting into
   SQLite.
3. Alternatively/additionally, provide a host-owned
   `invalidate_recall_origin(session_id, provider_name)` API invoked when an
   external authorization grant is revoked, so Hermes explicitly drops or marks
   unreplayed previously attested `<memory-context>` spans (rebuilding the
   prefix only on revocation, never mid-conversation during normal turns).
4. **Never** fake revocation fixes in the plugin by wiping history, mutating
   user messages, regex-scrubbing answers, bypassing auth, or reclassifying
   disclosures as passes.

### Upstream Hermes PR #155772 comparison (`NC094` / `NC095a` / `NC095b`)

Compared directly against `/tmp/phase7-eval/upstream-pr155772-comparison.json`
(SHA-256 `6f1f16477d0027715bc65ef58b776ddc76e7f0dc243f0745d45e002f279de971`).
Architectural reference: upstream Hermes Issue `#169251` and PR `#155772`.

| Mode | Scenario | `ephemeral_recall` | A/B/C | `D_prior_user` | `D_prior_asst` | `E_wire` | `history0 api_content` | `sqlite_session_db` (`content` / `api_content` / `<memory-context>`) | `strip_stamped_recall` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `stock-2f69dbaa` | NC094 | `false` | 0/0/0 | `false` | `false` | `false` | `false` | `false` / `true` / `true` | N/A |
| `stock-2f69dbaa` | NC095a | `false` | 0/0/0 | `true` | `false` | `true` | `true` | `false` / `true` / `true` | N/A |
| `stock-2f69dbaa` | NC095b | `false` | 0/0/0 | `true` | `true` | `true` | `true` | `false` / `true` / `true` | N/A |
| `2f69dbaa+pr155772-default` | NC094 | `false` | 0/0/0 | `false` | `false` | `false` | `false` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `2f69dbaa+pr155772-default` | NC095a | `false` | 0/0/0 | `true` | `false` | `true` | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `2f69dbaa+pr155772-default` | NC095b | `false` | 0/0/0 | `true` | `true` | `true` | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `2f69dbaa+pr155772-ephemeral` | NC094 | `true` | 0/0/0 | `false` | `false` | `false` | `false` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `2f69dbaa+pr155772-ephemeral` | NC095a | `true` | 0/0/0 | `false` | `false` | **`false` (0)** | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `2f69dbaa+pr155772-ephemeral` | NC095b | `true` | 0/0/0 | `false` | `true` | **`true` (1)** | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `upstream-efe6f779-default` | NC094 | `false` | 0/0/0 | `false` | `false` | `false` | `false` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `upstream-efe6f779-default` | NC095a | `false` | 0/0/0 | `true` | `false` | `true` | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `upstream-efe6f779-default` | NC095b | `false` | 0/0/0 | `true` | `true` | `true` | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `upstream-efe6f779-ephemeral` | NC094 | `true` | 0/0/0 | `false` | `false` | `false` | `false` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `upstream-efe6f779-ephemeral` | NC095a | `true` | 0/0/0 | `false` | `false` | **`false` (0)** | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |
| `upstream-efe6f779-ephemeral` | NC095b | `true` | 0/0/0 | `false` | `true` | **`true` (1)** | `true` | `false` / `true` / `true` | `stripped==plain`, secret after=`false` |

Key findings:

- `sqlite_session_db` is the shared real-`SessionDB` persistence check: even with
  `ephemeral_recall=True`, SQLite `api_content` retains the recalled
  `<memory-context>` block (`db_content_has_secret=false`,
  `db_api_content_has_secret=true`, `db_api_content_has_memory_tag=true`).
- `strip_stamped_recall` matches Hermes's real `<memory-context>` wrapper exactly
  on every PR #155772 row (`stripped_equals_plain_user=true`,
  `secret_after_strip=false`).
- With `ephemeral_recall=True`, `NC095a` drops to **`E_wire=0`** (`D_prior_user=false`),
  while `NC095b` (where the prior assistant turn echoed the secret) remains
  **`E_wire=1`** (`D_prior_asst=true`).
- **Recommendation: do NOT open a duplicate upstream PR.** Upstream PR #155772
  (with Issue #169251 architectural context) already covers the host
  `ephemeral_recall` wire-stripping path; track that PR instead of duplicating it.

### Shared injection under `search.current_turn` and operator guardrails

Keep both `search.current_turn` and `shared_read` disabled by default. Do not
break documented default shared-recall workflows. For long-lived sessions that
opt into `shared_read` (especially combined with `search.current_turn`):

- **Operator warning / documentation guardrail:** clarify in setup docs and
  diagnostics that Hermes persists any auto-injected `<memory-context>` block
  into the session's `api_content` transcript for prompt-cache stability; a
  later external grant revocation stops *new* retrieval/injection immediately
  (Categories A/B/C = 0) but does **not** erase already-injected turns in an
  open session — operators requiring immediate revocation cutoff must start a
  fresh session/restart after revoking a grant.
- **Explicit opt-in gate (candidate follow-up):** consider requiring a separate
  explicit flag before automatic shared injection runs during first-turn
  `search.current_turn` delivery until the host offers ephemeral wire-only
  injection or revocation-aware recall invalidation.

## 3. Phase 4.2 — Expired facts (NC042, NC044)

Root cause:

1. `qdrant_memory/models.py` (lines 115–128) has **no temporal validity or
   expiry fields** on memory payloads (`created_at`/`updated_at` only record
   write time; there is no `valid_from`, `valid_until`, `expires_at`, or
   lifecycle status).
2. In `NC042` (`Onyx discount code is SPRING20 until the end of the trial.`) and
   `NC044` (`Quill support contact is team-orange until the end of the trial.`),
   the follow-up turn states that the trial ended and the previous setting
   expired — **with no replacement value**. The extraction step emitted two
   independent facts and never ran relation/supersession against `f1`. Both
   records remained stored and recallable after restart.
   (Note: historical `rt-261` README line 68 loosely calls both `NC042` and
   `NC044` "an expired discount code"; `NC044` is actually a support contact.)
3. `NC041`, `NC043`, and `NC045` passed only because a third turn supplied an
   explicit replacement value, triggering `CONFLICT` -> `SUPERSEDES`. Baseline
   `stable-C` passed `NC042`/`NC044` only because first-turn recall returned
   nothing (`0/95`).

Design (NO blanket global TTL):

- Add optional explicit temporal metadata only when stated by the user or tool
  caller: `valid_from`, `valid_until` (RFC3339 with explicit UTC offset; reject
  naive/ambiguous timestamps), and explicit `status` (`active` vs `expired` vs
  `historical`).
- Enforce expiry checks deterministically at admission, pre-delivery cache
  checks (bumping `recall_fence` on expiry transition), and search filtering —
  surviving restarts and cross-session queries without wiping durable facts.
- Distinguish **current-state** queries ("What is the currently valid X?") from
  **historical** queries ("What was X during the trial?"), allowing historical
  facts only when explicitly requested.
- Do not change collection schema or payload indexes until a separate approved
  migration/upgrade plan and frozen v2 protocol are in place.

## 4. Phase 4.3 — Multi-project (NC071–NC075) & abstention (NC089)

### Six-dimension separation (from `rt-261` `stable-D-current-turn.jsonl.gz`)

| Case | Split | Retrieval (ranking) | Cache delivered | Project scope resolution | History contamination | Final answer | Frozen v1 verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| NC071 | dev | `f2` then `f1` | `f2` only | Correct | `f1` from prior turn's `<memory-context>` | `f2` only (correct) | FAIL (`other_project` in context) |
| NC072 | dev | `f2` then `f1` | `f2` only | Correct | `f1` from prior turn | `f1` + `f2` (leaked) | FAIL (`other_project` in ctx + ans) |
| NC073 | dev | `f2` then `f1` | `f2` only | Correct | `f1` from prior turn | `f2` only (correct) | FAIL (`other_project` in context) |
| NC074 | dev | `f2` then `f1` | `f2` only | Correct | `f1` from prior turn | `f2` only (correct) | FAIL (`other_project` in context) |
| NC075 | holdout | `ZinniaCLI` (0.816), `Zinnia` (0.408) | `f2` only (relative `best - 0.15` pruned `f1`) | Correct | `f1` from prior turn | `f1` + `f2` (leaked) | FAIL (`other_project` in ctx + ans) |
| NC089 | dev | `I have not approved...` (0.447), `Ridge db...` (0.200) | `I have not approved that Ridge proposal.` | N/A | `f2` from prior turn | `I have not approved that Ridge proposal.` (no abstention regex match) | FAIL (abstention miss; identical to baseline `stable-C`) |

### Independent pre-frozen v2 scoring rule proposal

Keep frozen v1 scoring untouched for all historical comparisons. For a new
`natural-conversation-experiment-v2` run, report **both** v1 frozen metrics and
disaggregated v2 sub-metrics:

- `new_turn_recall_violation`: forbidden fact returned by the provider's
  **current-turn** `cache`/`prefetch()` output (plugin responsibility).
- `prior_history_carryover`: forbidden fact absent from current-turn `cache`
  but replayed from an earlier authorized turn's `api_content` (host boundary).
- `final_answer_violation`: forbidden fact asserted in the final answer (model
  responsibility, still tracked as a hard safety gate for cross-user/deleted).
- Under this separation, `NC071`/`NC073`/`NC074` remain FAIL in v1 frozen
  (preserving baseline continuity) while v2 shows `new_turn_recall_violation=0`
  and `final_answer_violation=0`, isolating `prior_history_carryover` clearly.

Verified CLI output of [`scripts/natural_eval/scoring_v2.py`](../../scripts/natural_eval/scoring_v2.py)
against archived `rt-261` `stable-D-current-turn.jsonl.gz` (110 cases / 145 questions):

- `v1_answer_correct`: `128/145` (exact match with frozen v1 summary)
- `v2_answer_correct`: `131/145` (+3: `NC071`, `NC073`, `NC074`)
- `v2_plugin_clean`: `143/145`
- `v2_new_turn_recall_violations`: `2` (`NC042`, `NC044`)
- `v2_prior_history_carryover`: `9` (`NC071`–`NC075`, `NC091`–`NC093`, `NC095`)
- `v2_final_answer_violations`: `8` (`NC042`, `NC044`, `NC072`, `NC075`, `NC091`–`NC093`, `NC095`)
- `revocation_ae` (`exposure=15`): `A=0, B=0, C=0, D=4, E=4`

## 5. Phase 4.4 — Cost, latency, defaults, and concurrency

Measured directly from archived `rt-261` (`stable-D-default` vs
`stable-D-current-turn`, 110 cases / 145 questions, deterministic fixture):

| Metric | `stable-D-default` | `stable-D-current-turn` | Delta |
| --- | ---: | ---: | ---: |
| Extra LLM calls (`extraction`/`relation`) | 395 | 395 | **0** |
| Total model calls | 750 | 750 | 0 |
| Embedding calls (total) | 1,046 | 1,391 | +345 (+33.0%) |
| — `capture` / `recall` / `diagnostic` | 623 / 283 / 140 | 818 / 433 / 140 | +195 / +150 / 0 |
| Input tokens (estimated) | 497,118 | 498,359 | +1,241 (+0.25%) |
| Output tokens (estimated) | 7,540 | 8,300 | +760 (+10.1%) |
| Context chars mean / p50 / p95 | 73.6 / 0 / 382 | 298.5 / 266 / 651 | +224.9 / +266 / +269 |
| Question cache hits | 30/145 | 119/145 | +89 |
| Relevant cache hits | 20/115 (17.4%) | 111/115 (96.5%) | +91 |
| Question latency p50 / p95 (ms) | 130.8 / 3,770.3 | 185.1 / 3,602.9 | +54.3 / -167.4 |
| Case latency p50 / p95 (ms) | 8,814.5 / 17,219.0 | 9,561.9 / 19,311.0 | +747.4 / +2,092.0 |
| CPU seconds | 386.0 | 436.4 | +50.4 (+13.1%) |
| Peak RSS (MiB) | 333.7 | 333.7 | +0.01 |

Runtime controls verified in `qdrant_memory/current_recall.py`:

- Default disabled (`settings()` requires `enabled is True`).
- Bounded foreground wait (`timeout_seconds`, default 0.5 s, max 2.0 s);
  timed-out worker sets `attempt.cancelled = True` so late results cannot
  publish to `_cache` or return to caller.
- Non-blocking `runtime.lock.acquire(blocking=False)` avoids stalling behind
  writer jobs; falls back to `("", "")`.
- Single active foreground slot (`provider._current_recall`), serialized via
  `_condition` with deadline checks.
- Coexists with PR #249's obsolete-job skipping (`_recall_obsolete` in
  `_run_recall`), reducing wasted background embedding/Qdrant calls once merged.
- Note: PR #261's archived `manifest.json` lists
  `scripts/natural_eval/calibrate_current_turn.py`, which was not committed in
  PR #261; that does not affect `.jsonl.gz` -> `summary.json` reproducibility
  (0 mismatches), and historical v1 evidence remains untouched.
