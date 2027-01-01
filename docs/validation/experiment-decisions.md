# Experiment decisions

This index preserves decisions at the cited revisions. PR links show subsequent review and landing status. Rebase merges rewrite branch commits, so reports on `main` are linked by path and bound by the recorded fixture digests. The linked reports own the fixtures, digests, environment details, reproduction commands and raw results where available. Historical fields absent from those artifacts are unknown.

| ID / hypothesis | Observation at the recorded revision | Decision and reason to reconsider |
| --- | --- | --- |
| [BM25-152](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/152). Hybrid retrieval could improve multilingual recall. | Original Recall@8 deltas were +0.10 mixed, +0.02 Chinese versus a +0.10 gate, and +0.04 English. A separately frozen local cohort produced respectively −0.019, 0 and 0. [Original report](https://github.com/cnkang/hermes-plugin-qdrant-memory/blob/81f42c74a7ee15608d8f95349ddf1b2197f73a1d/experiments/results/BM25_VALIDATION_REPORT.md), [independent cohort](https://github.com/cnkang/hermes-plugin-qdrant-memory/blob/81f42c74a7ee15608d8f95349ddf1b2197f73a1d/experiments/results/BM25_INDEPENDENT_LOCAL_REPORT.md) | **NOT BENEFICIAL UNDER TESTED CONDITIONS** (independent test: **NO-GO**). PR #152 closed unmerged; keep dense retrieval as the default. Reconsider with a specific tokenizer, sparse-index or corpus change that addresses the failed slice. |
| [MQ-04](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/191). Changed extraction instructions could improve admission. | Local qwen3:8b at temperature 0. Of 72 scheduled calls on 18 frozen cases, 17 shipped outputs were scorable, 18 candidate outputs were lost, 37 calls never ran. [Immutable evidence](https://github.com/cnkang/hermes-plugin-qdrant-memory/tree/9f59a2aec141bfe4fc032a49f74a052ca9a067f6/docs/validation/mq04-phase3-admission), [summary on main](mq04-phase3-admission/README.md) | **INCONCLUSIVE**. Repeat only under a new preregistration with audited scoring, journaled results and a resource guard. Preserve the interrupted run. |
| [MQ-final](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/200). Retrieved records could improve constrained answers. | 14 synthetic memories and eight questions. With context 8/8, without 2/8, both abstained on 2/2 unknowns. All 16 requests completed. Prompt tokens 2,094 and 880. [Report and raw artifacts](mq-final-answer-2026-12-10/README.md); dataset SHA-256 `e69fb9a3…08d37` | **EXPERIMENTAL**. Establish whether the outcome transfers to independently captured memories, corrections and multi-session tasks. |
| [MQ-disclosure](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/201). Preview and expansion could save context. | Same eight questions, 19–123 code points per record, simulated expansion. Correct answers / prompt tokens: full 8 / 2,094, compact 5 / 2,042, expanded 6 / 2,579, adaptive 8 / 2,335. [Protocol and results](mq-disclosure-pilot.md) | **NOT BENEFICIAL UNDER TESTED CONDITIONS**. Full delivery stays the default; no preview or expansion is in the default recall path. Reconsider for longer records and real, authorized expansion only if a representative workload justifies the extra call. |
| [MQ-handoff](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/217). Explicit decisions could remain accurate after correction, deletion and restart across a scoped handoff. | Frozen 12-case pilot, three local qwen3:8b lanes, 36 completed calls: no-memory 2/12, published Runtime 0.7.3 12/12, development source 12/12. Both memory lanes preserved ordered corrections, deletion, replay and scope isolation, with no duplicated or foreign records. [Protocol, journals and report](mq-handoff-v1/README.md) | **EXPERIMENTAL**. Published and development Runtime performed equally in this constrained single-model synthetic pilot. No default, ranking or release change; real multi-host automatic memory, revocation and long-running project benefit remain unverified. |
| [MQ-realwork](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/219). Realistic multi-session decisions, rejected options, conventions, CI fixes and authority conflicts could expose memory failures. | Frozen 12-case suite across 10 project scenarios, three local qwen3:8b lanes: no-memory 2/12, public Runtime 0.7.3 11/12, development source 11/12. Both memory lanes returned all required sources, preserved correction, deletion, scope and abstention, and idempotent replay; their only miss was one phrase `run SMOKE9` under strict exact-code grading. [Protocol, journals and report](mq-realwork-v1/README.md) | **EXPERIMENTAL**. No quality difference between release and development, and no memory-content failure on this cohort. Do not change defaults. Validate real host sessions, a frozen code-containment grader and independent cohorts before further claims. |
| [Context-198](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/198). Whole records could preserve qualifiers in mixed prefetch. | The fixture changed from two partial and one intact record to two complete short records. [Candidate diff and regressions](https://github.com/cnkang/hermes-plugin-qdrant-memory/commit/ad9a97aaa35e442d86d95217f1dd35ddb296ebfc) | Merged on [development main](https://github.com/cnkang/hermes-plugin-qdrant-memory/commit/f85cd307c4bd86f378a3e5604473542d8fdddcdb), not in Runtime 0.7.3. Task benefit remains **EXPERIMENTAL**. Check the serialized host budget, ordering, grants, deletion and revocation per delivery surface. |
| [MQ-growth-203](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/203). Correction, replay and scope could stay exact as an embedded corpus grows. | 360 synthetic records over two users and three restarted sessions, controlled embedder. The first run stopped at its first checkpoint and stays incomplete; the amended scoped-integrity run passed every gate. Write p95 1.41 ms for the first 100 and 3.671 ms for the next 260 on one machine. [Protocol and observations](mq-growth-v1/protocol.md) | **EXPERIMENTAL** lifecycle evidence on `main`; no search-threshold or default change. Task benefit, model recall, crash survival and server scale need separate evidence. |
| [Lesson-199](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/199). A bounded evaluator could distinguish supported lessons. | Three confirmations and nine negative or conflicted cases on one synthetic claim. [Fixture report](lesson-evidence-v1.md); fixture SHA-256 `7847fe4a…37c19` | **EXPERIMENTAL**. Establish coverage across independent tasks, revisions and trustworthy host artifacts before considering production admission. |
| [Shadow-202](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/202). A shadow classifier could evaluate a candidate separately from supplied evidence. | Development CLI takes bounded input and emits a decision. It requires neither model inference nor a production hook. [Shadow contract](lesson-shadow.md) | **EXPERIMENTAL**. Real-model extraction and independently authenticated host provenance precede any production design. |
| [current-turn-v1](current-turn-v1/README.md). Bounded recall driven by the current question could improve automatic injection. | Frozen 40 development and 20 holdout cases, embedded Qdrant and deterministic concept embeddings. Candidate D effective recall was 0.750 and 0.778, versus baseline 0.389 and 0.306. | **EXPERIMENTAL**. Implement only as an opt-in mode with an operator-calibrated threshold. Default change is **NO-GO** pending real multilingual model validation. |
| MQ-04-guarded-v1. Optional deterministic admission checks could reduce unwanted automatic memories without another LLM call. Follows MQ-04. | New 44-case synthetic holdout with 53 fixed candidates, embedded Qdrant, baseline `ac38e4b`. Unwanted persisted candidates: baseline 31/34, guarded 18/34; both retained 19/19 valid candidates. [Protocol and results](mq04-guarded-admission-v1/README.md) | **EXPERIMENTAL**. Keep guarded admission and clarified instructions opt-in. Real-model extraction and Native context delivery remain untested. |

The [natural-conversation baseline v1](natural-conversation-v1/README.md) extends
these earlier pilots to automatic capture and recall through real Hermes hosts.
At Runtime main `ac38e4b255ab0bc848ddadb9c34c90b02c5bb91b` and release v0.8.1,
deterministic fixture lanes stored most durable facts but delivered no memory
on the first question of a fresh session. **EXPERIMENTAL**; real-model lanes
were unavailable.

The [current-turn candidate v1](natural-conversation-candidate-v1/README.md)
repeated that fixture suite on Runtime `26adece` and Hermes v1.1.1. The default
lane matched baseline answers and stored records. Opt-in current-turn recall
raised first-turn effective recall from 0/95 to 90/95, and failed abstention
23/30, cross-user leakage 4, and topic-switch recall 15/20. **EXPERIMENTAL**.
Keep `search.current_turn` disabled by default.

## Adding or revisiting a decision

Give the record an ID, hypothesis, changed condition and link to the prior decision. Freeze independent fixtures, hashes, scoring rules, safety gates and resource limits before running the candidate. Record the released and development commits, Qdrant version/mode, model digests, settings, hardware, corpus size and distribution, per-case failures, costs, uncertainty and raw evidence. Distinguish calibration from confirmation. Preserve immutable evidence and append a superseding record when conditions change.

Use **ADOPTED** only after independent acceptance and production gates. Use **EXPERIMENTAL** for bounded research, **NOT BENEFICIAL UNDER TESTED CONDITIONS** for a completed negative test, **INCONCLUSIVE** for inadequate evidence, and **DEFERRED** for a documented reason to wait. Reserve **REJECTED ON FUNDAMENTAL GROUNDS** for an unresolved architectural, ownership or security conflict. Elapsed time or a new version alone does not authorize rerunning or enabling a candidate.

## OR-450 · free chat completion budget

**EXPERIMENTAL**. Freeze before the first 450-second run. At
[4cb4433](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/53125435400/job/164509906538)
C-default NC035 began another chat request at 296.819 seconds and timed
out at 300. NC036 was never reached. No baseline quality score exists.
Hypothesis: additional wall time can let the same isolated worker finish.
Keep that revision's development and holdout JSON, ordered 15 cases, C/D/F
arms, Hermes pin, v1/v2 scoring, zero-price Gemma 4 31B free route and pinned
Ollama qwen3-embedding:0.6b. No Runtime default changes.

Allow 450 seconds per case in every arm. Retain request and drain limits of
90 and 60 seconds, three transient retries and 45 minutes for the entire job.
Reserve the last five minutes for evidence and cleanup. Do not start a case
without its full budget. A checkpoint is incomplete and cannot be scored.
Require NC035 to finish and NC036 to start for evidence of progress. Require
all 45 worker results, zero failures, unchanged authorization boundaries and
no paid requests for a complete comparison. Record each failure and stop at
the limits. Do not combine scores with the 300-second runs or promote an
experimental default from this probe.
