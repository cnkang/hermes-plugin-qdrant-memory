# Current-turn recall experiment v1

Decision: **EXPERIMENTAL**. Candidate D is implemented as an opt-in mode.
Changing the default is **NO-GO** until a real multilingual embedding model and
representative host workloads confirm the result.

The [protocol](protocol.md) and both datasets were frozen in commit `78fbad0`,
before evaluation. Baseline: development `ac38e4b`; release v0.8.1
(`7d015a3892fa865d9c0e22700c8576e9575681c3`) has the same provider code.

## Evidence

- `development-run/` and `holdout-run/`: 320 and 160 candidate runs, all completed
  without execution errors. No candidate delivered a foreign, deleted, superseded
  or revoked record.
- `implementation-development.json` and `implementation-holdout.json`: the implemented
  opt-in provider on the same frozen cases, with a 150 ms budget.
- `performance.json`: separate baseline performance probes.
- `native/`: real Hermes conversation traces with a deterministic local model endpoint.

The comparison used persistent embedded Qdrant through qdrant-client 1.20.1,
Python 3.14.11, Linux with 4 CPUs, and deterministic bilingual concept vectors.
Each split contains 14 private records for two users and one shared record.
No trained embedding model, Qdrant Cloud service or real chat model was used.
The recorded `additional_llm_calls` value is zero by design: the evaluated recall
paths make no language-model calls. The evaluator did not measure this value
independently.
Cloud latency and cold starts were simulated locally.

### Development

| Candidate | Effective recall | Irrelevant records | Precision | Exact cases | Query embeddings | Foreground p50 / p95 ms | Fixture gates |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A baseline | 0.389 | 154 | 0.089 | 2/40 | 0 | 0.82 / 61.32 | — |
| B lexical relevance check | 0.319 | 77 | 0.135 | 4/40 | 0 | 0.07 / 0.59 | fail |
| C expanded cache rerank | 0.528 | 79 | 0.202 | 4/40 | 0 | 0.05 / 6.87 | fail |
| D bounded current recall | 0.750 | 28 | 0.500 | 27/40 | 32 | 41.15 / 150.21 | pass |
| E first turn only | 0.611 | 154 | 0.130 | 10/40 | 11 | 0.05 / 150.17 | fail |
| F explicit historical queries | 0.389 | 140 | 0.097 | 4/40 | 3 | 0.05 / 16.26 | fail |
| G existing on_turn_start | 0.750 | 28 | 0.500 | 27/40 | 32 | 14.24 / 153.60 | pass |
| H proposed earlier host hook | 0.750 | 28 | 0.500 | 27/40 | 32 | 7.47 / 156.30 | pass |
| Implemented opt-in | 0.833 | 0 | 1.000 | 34/40 | 34 | 11.51 / 150.24 | — |

### Holdout

| Candidate | Effective recall | Irrelevant records | Precision | Exact cases | Query embeddings | Foreground p50 / p95 ms | Fixture gates |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A baseline | 0.306 | 75 | 0.074 | 1/20 | 0 | 0.41 / 6.85 | — |
| B lexical relevance check | 0.194 | 21 | 0.160 | 2/20 | 0 | 0.05 / 0.11 | fail |
| C expanded cache rerank | 0.528 | 34 | 0.227 | 2/20 | 0 | 0.04 / 3.54 | fail |
| D bounded current recall | 0.778 | 14 | 0.517 | 14/20 | 16 | 21.08 / 150.55 | pass |
| E first turn only | 0.500 | 75 | 0.118 | 5/20 | 6 | 0.03 / 49.37 | fail |
| F explicit historical queries | 0.361 | 60 | 0.104 | 3/20 | 3 | 0.03 / 12.70 | fail |
| G existing on_turn_start | 0.778 | 14 | 0.517 | 14/20 | 16 | 16.45 / 104.24 | pass |
| H proposed earlier host hook | 0.722 | 14 | 0.500 | 13/20 | 16 | 2.10 / 39.59 | pass |
| Implemented opt-in | 0.778 | 0 | 1.000 | 16/20 | 17 | 13.43 / 78.39 | — |

Effective recall counts only labeled relevant records in the current automatic
injection. Query embedding counts cover foreground delivery; background preparation
is recorded separately in the raw data. The implemented mode also filters background
cache entries by the same relevance threshold, which removes the irrelevant records
that prototype D retained when reusing its cache. Its concurrent-session cases count
one additional embedding because the second session also performs current-turn recall.

## Decisions

| Candidate | Decision |
| --- | --- |
| A | Retain as the default pending real-model validation. |
| B | **NO-GO**: reduced recall and retained irrelevant records. |
| C | **NO-GO**: cannot recover first-turn or invalidated cache misses and retained many irrelevant records. |
| D | Implement opt-in only. |
| E | **NO-GO** as a complete solution: later topic changes retain baseline behavior. |
| F | **NO-GO** as a complete solution: helps only explicitly historical questions and loses some short follow-ups. Preserve the existing explicit search tool. |
| G | **NO-GO** for additional complexity: same holdout quality as D, while the host calls `on_turn_start` immediately before `prefetch`. |
| H | **NO-GO**: no upstream change is required. Starting before `on_turn_start` used the previous identity in the identity-change cases and discarded that result. |

## Native host results

Each of the three Hermes versions completed 41 baseline turns and 41 opt-in turns
across the `cli`, `telegram`, `tui` and `desktop` agent platforms. With the
experiment's 150 ms budget, some opt-in turns returned no automatic memory because
the search exceeded that budget: 3 turns on minimum, 2 on stable and 5 on main.
A supplemental stable run with the implementation's default 500 ms budget delivered
the expected result on all 21 CLI and Telegram turns. Explicit search returned the
requested record in the full baseline and 150 ms opt-in runs.

The native trace reuses one embedding fixture across a provider restart and wraps
it again, so some post-restart embedding trace events appear twice. These duplicate
trace entries are instrumentation artifacts.

## Limitations and recorded deviations

- Both datasets were authored for this task. The holdout has a separate corpus and
  different wording, but it is not an external dataset. The fixture's concept vectors
  make the chosen relevance threshold easier to separate than in a real model.
- Development ran while the machine had substantial disk and CPU load. Several
  ordinary searches exceeded 150 ms. These failures remain in the raw data.
- The summary field `cache_reused` counts only status `cache`; C records `rerank`,
  and the implementation verification reuses the direct-provider harness, which
  records `baseline`. Those summary fields therefore undercount reuse for C and the
  implementation. The implementation's `timeouts_or_busy` field is likewise not
  populated; inspect its per-case context and latency.
- C's expanded candidate list was collected by an additional background search in
  the experiment. A production version would retain more results from the original search.
- H is a simulation with 100 ms of host work in latency scenarios. G starts at the
  existing turn-start hook.
- Experimental candidates other than A did not repeat every provider authorization
  step; they are research harnesses. The implemented path performs those checks.
- The opt-in implementation defaults to a 500 ms wait, within the allowed maximum of
  2 seconds. Verification above used the experiment's 150 ms budget.
- Native restart tests reopen the provider and create a new agent in the same process.
  They do not drive the interactive CLI, messaging transports or Desktop UI.

## Reproduce

From the repository root, put this checkout and the selected Hermes checkout first
on `PYTHONPATH`, and use a disposable `HOME` and `HERMES_HOME`:

```bash
python scripts/evaluate_current_turn.py --split development --output /tmp/current-turn-dev
python scripts/evaluate_current_turn.py --split holdout --output /tmp/current-turn-holdout
python -m scripts.evaluate_current_turn_implementation --split holdout --output /tmp/current-turn-impl.json
python -m scripts.evaluate_current_turn_performance --output /tmp/current-turn-performance.json
python -m scripts.evaluate_current_turn_native --output /tmp/current-turn-native.json
python -m scripts.evaluate_current_turn_native --current-turn --output /tmp/current-turn-native-optin.json
```

The original A–H comparison should be reproduced from commit `c863533` or with the
default configuration; the implemented option remains disabled by default.
