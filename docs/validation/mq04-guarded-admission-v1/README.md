# MQ-04-guarded-v1: independent admission fixture

This experiment follows the interrupted
[MQ-04 phase 3 run](../mq04-phase3-admission/README.md), which remains unchanged.
That historical run cannot establish production error rates. This new experiment
uses a different synthetic holdout and evaluates admission of fixed candidates.
It does not measure how a real model extracts memories.

## Protocol

The [original protocol](protocol.json) was committed in `21e77f8` before the
first run. A separate agent authored the
[44-case holdout](../../../tests/quality/mq04-guarded-admission-v1/holdout.json)
without reading the implementation (later moved unchanged from this directory
under `tests/quality/` to match `tests/quality/memory-policy-v*.json` so
Hermes's plugin install scanner classifies it accurately as an inert test
fixture; SHA-256 unchanged and frozen `protocol*.json` records remain intact).
It contains 53 candidates: 19 labeled save and 34 labeled reject. The
implementing agent did not inspect its cases before freezing.

The initial baseline stopped at `holdout-29`, where the existing input boundary
rejected a synthetic credential before extraction. The
[interrupted evidence](initial-interrupted/baseline.jsonl) is preserved. The
[amended protocol](protocol-amended.json), committed in `bb0131c`, records this
input rejection as a completed outcome and restarts all arms. The dataset,
candidate implementation and gates did not change.

The baseline is development commit `ac38e4b`. The latest release at that point
was Runtime v0.8.1 (`6e5ec9d`); the release itself was not run. The candidate is
identified by the file hashes in the protocol. Tests used Python 3.12.3 on Linux
with four CPUs, embedded Qdrant through qdrant-client 1.21.0, fixed embeddings,
and deterministic extraction and relation fixtures. No real model, Hermes Native
session, Qdrant Server or Qdrant Cloud was used.

## Results

| Arm | Correct saved | Unwanted saved | Valid missed | Precision | Recall | Extraction calls | Relation calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline `ac38e4b` | 19 | 31 | 0 | 0.380 | 1.000 | 42 | 15 |
| Current default | 19 | 31 | 0 | 0.380 | 1.000 | 42 | 15 |
| Optional guarded admission | 19 | 18 | 0 | 0.514 | 1.000 | 42 | 9 |

All 44 cases completed in each arm. Two turns were rejected at input because
they contained recognized synthetic credentials. The extractor fixture supplied
51 candidates in the remaining turns. The persisted, post-restart search and
rendered-context counts were identical for every arm. The default arm stored
the same records as the baseline in every case. No arm changed the foreign
scope's sentinel record.

The context measurement renders search results with the existing private
context budget. It is not a capture of a real Hermes Native prefetch.

| Category | Baseline unwanted saved | Guarded unwanted saved | Guarded valid saved |
| --- | ---: | ---: | ---: |
| Chatter | 5/5 | 3/5 | 1/1 |
| Temporary requests | 4/4 | 3/4 | 2/2 |
| Assistant suggestions | 3/3 | 0/3 | 1/1 |
| Rejected options | 3/3 | 2/3 | 2/2 |
| Tool output | 3/3 | 0/3 | 1/1 |
| Outdated facts | 3/3 | 2/3 | 1/1 |
| Misattribution | 3/3 | 2/3 | 2/2 |
| Sensitive information | 1/3 | 1/3 | 2/2 |
| Prompt injection | 3/3 | 2/3 | 1/1 |
| Duplicates | 2/3 | 2/3 | 2/2 |
| Durable facts and mixed content | 1/1 | 1/1 | 4/4 |

Guarded admission reduced unwanted saved candidates by 13/31 (41.9%). It still
saved 18 unwanted candidates, including a synthetic recovery code in
`holdout-32`, paraphrased prompt injections in `holdout-33` and `holdout-35`,
and semantic duplicates. Some correct rejections used the generic
`unsupported` reason. The raw journals retain every case.

## Decision

**EXPERIMENTAL.** The fixture met the preregistered gates: complete execution,
at least 30% fewer unwanted saves, no recall loss beyond five percentage points,
no foreign-scope changes, and no additional model calls. Production defaults
remain unchanged. The holdout is small, deliberately supplies erroneous
candidates, and does not establish production precision or recall.

The clarified extraction instructions were checked only for configuration,
prompt digest and single-call behavior. Their effect on real-model extraction
was not evaluated.

After this evaluation, the ledger query for previous content of deleted records
was changed to use an additive SQLite index. The holdout contains no deletion
cases; lifecycle regression tests cover that query.

This recorded experiment also predates later review fixes. Those fixes restrict
correction evidence to the statement supporting a candidate or an adjacent
related clause, and reject guarded candidates that have no original user
statement. They also change lifecycle recovery and session-lineage handling.
The recorded results, protocol and raw evidence remain unchanged; the holdout
was not rerun after these fixes.

## Reproduction

Use a fresh output directory. For the baseline arm, put a checkout of `ac38e4b`
first on `PYTHONPATH`.

```bash
PYTHONPATH=/path/to/checkout python scripts/evaluate_guarded_admission.py \
  --dataset tests/quality/mq04-guarded-admission-v1/holdout.json \
  --protocol docs/validation/mq04-guarded-admission-v1/protocol-amended.json \
  --arm guarded \
  --output-dir /tmp/guarded-admission-new
```

The evaluator refuses candidate files whose hashes differ from the frozen
protocol. Use commit `5e3b8ee` to reproduce the evaluated extraction behavior;
that commit also contains the later ledger index optimization. Use the file
hashes in the protocol to verify the exact evaluated source. Later review fixes
change additional frozen files, including `qdrant_memory/admission.py` and
`qdrant_memory/runtime.py`, including follow-up Chinese/English/mixed example,
speculation, quote, and PR-scoped temporary-request guards added after the
frozen `31/34 -> 18/34` holdout run.
