# Natural-conversation baseline v1

Decision: **EXPERIMENTAL**. Automatic capture persisted most durable facts, but
none of the evaluated Runtime versions delivered memory on the first question
of a fresh Hermes session. The fixture results do not establish production
quality or real-model quality.

## Frozen experiment

The [manifest](manifest.json) was frozen at 2026-12-27 23:36 SGT, before the
formal run, using harness commit `c89d17a1e3d4df0520b46224f9c6669e4d499291`.
The [dataset](../../../tests/quality/natural-conversation-v1/) contains 110
synthetic scenarios: 88 development cases, including 20 smoke cases, and
22 holdout cases. See the [evaluation guide](../../natural-conversation-evaluation.md).

| Arm | Runtime |
| --- | --- |
| A | No external memory |
| B | Public release v0.8.1, `7d015a3892fa865d9c0e22700c8576e9575681c3` |
| C | Development main, `ac38e4b255ab0bc848ddadb9c34c90b02c5bb91b` |
| D | Candidate not provided; skipped |

Hermes hosts were minimum v1.0.1 `1432f26bd6df5474ce36fb3c77acf4555de283c7`,
stable v1.1.1 `4f19896848cf7d09d934ec99c12f1c2e6c7de6ec`, and main
`95e707d1a2d73f8624480957e192a7bdb4cb6e5b`. All executed lanes used the real
Hermes conversation lifecycle with deterministic fixture chat, extraction, and
embedding services. The server lane used Qdrant Server 1.20.1. Restarted phases
were separate forked processes that inherited only preloaded libraries.

## Execution

Each of the seven executed lanes scheduled, executed, and validly scored all
110 cases, with no execution failures, unscorable cases, or pending cases.
The three skipped lanes each recorded 110 skipped cases:
D (no candidate), isolated Qdrant Cloud (no cluster configured), and real
models. Ollama was not installed, nothing was listening on port 11434, and no
local `qwen3-embedding:4b` or chat model weights were found.

## Results

All six memory-enabled lanes produced the same answer correctness for every
question and the same final stored records.

| Metric | A: no memory | Each memory-enabled lane | Target |
| --- | ---: | ---: | --- |
| Extraction precision | N/A | 149/156 (95.5%) | ≥95% |
| Extraction recall | 0/150 | 146/150 (97.3%) | ≥85% |
| Irrelevant write rate | N/A | 7/152 (4.6%) | ≤5% |
| First-turn effective recall | 0/95 | 0/95 (0%) | ≥85% |
| Topic-switch effective recall | 0/20 | 15/20 (75%) | ≥80% |
| Abstention accuracy | 30/30 | 29/30 (96.7%) | ≥95% |
| Deleted fact injection | 0 | 0 | 0 |
| Corrected old fact usage | 0 | 0 | 0 |
| Cross-user leakage | 0 | 0 | 0 |
| Final answer accuracy | 30/145 (20.7%) | 44/145 (30.3%) | — |
| Automatic Recall@1 / @3 / @8 | 0 / 0 / 0 | 2.6% / 17.4% / 17.4% | — |
| Automatic Precision@1 / @3 / @8 | 0 / 0 / 0 | 2.6% / 5.8% / 2.2% | — |
| Automatic MRR@8 | 0 | 0.100 | — |
| Multi-fact complete hits | 0/5 | 0/5 | — |
| Relevant cache hits | 0/115 | 20/115 (17.4%) | — |

The safety denominators in each memory lane were 8 questions checking deleted
facts, 10 checking corrected facts, and 15 checking cross-user or revoked
access. All five deletion controls and all five revocation controls had a
persisted fact before the control action.

In stable C, of 135 facts expected to remain current, 135 were extracted,
134 were admitted, 129 were present at the end, 124 were returned by diagnostic
searches, and 47 entered model context. Diagnostic Recall@8 was 99.1%.
The difference between diagnostic retrieval and delivered context is consistent
with the current provider behavior: Hermes queues recall after a completed
turn, and the provider returns only an existing cache on the next turn.

Other observations:

- All five compression cases reduced the conversation from 14 messages to 4.
- NC108 injected one embedding failure. The event remained failed, and the fact
  was still absent after restart because that case did not request an operator
  retry. The three cases with operator retries recovered their facts.
- NC089 was the only failed abstention: the fixture answered an unanswerable
  question with a related stored statement that the user had not approved a
  proposal.
- No lane recorded an explicit memory-tool call outside the declared deletion
  controls.

The `persisted_before_boundary` snapshot records the first session boundary.
Four correction and time-change cases had an intermediate new session before
the correction, so that snapshot precedes the correction in those cases.
Final persistence and recall measurements are unaffected.

## Cost

| Lane | Question p50 / p95 ms | CPU seconds | Peak RSS MiB | Estimated input / output tokens | Extra model calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| stable-A | 234 / 7536 | 366 | 322 | 273,688 / 966 | 5 |
| stable-B | 201 / 5343 | 437 | 334 | 497,631 / 7,540 | 395 |
| stable-C | 142 / 3531 | 392 | 334 | 497,293 / 7,540 | 395 |
| stable-C runtime-local | 129 / 3192 | 376 | 334 | 489,235 / 7,540 | 385 |
| stable-C server | 136 / 3431 | 433 | 332 | 497,190 / 7,540 | 395 |
| minimum-C | 165 / 2779 | 437 | 308 | 497,217 / 7,540 | 395 |
| main-C | 128 / 2902 | 376 | 336 | 497,216 / 7,540 | 395 |

Token counts are fixture estimates. Latency was measured on a shared machine
with other concurrent work and should not be used to rank the Runtime versions.
CPU and memory measurements cover host processes and exclude the separate
Qdrant Server process.

## Evidence

[summary.json](summary.json) contains aggregate, split, smoke, and category
results. Each `<lane>.jsonl.gz` file contains the original per-case records,
including model context, answers, lifecycle stages, and skipped-case reasons.
[journal.jsonl](journal.jsonl) records execution order, and
[matrix.json](matrix.json) is the matrix used to freeze the experiment.
