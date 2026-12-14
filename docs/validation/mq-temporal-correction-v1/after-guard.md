# Temporal correction probe after the occupied-write guard
This file adds a later run. It does not replace the [original
results](README.md): `initial.jsonl` and `observed.jsonl` remain the
baseline record (3/5, exit 1). The protocol, evaluator, fixtures and
pass rule are unchanged.

The [unchanged evaluator](../../../scripts/evaluate_temporal_correction.py)
ran on the Runtime source that adds the occupied-write guard (PR #209,
source commit `e6d472b7f235ae5af0eb3b8e059a877973586dfe`). The [raw
output](after-guard.jsonl) passed 5/5 and the command exited **0**.
| Case | Expected value (seconds) | Recovered | Self-link | Result |
| --- | ---: | ---: | --- | --- |
| Exact replay | 900 | 900 | No | PASS |
| Previously unseen older turn | 900 | 900 | No | PASS |
| Newer turn without replacement intent | 900 | 900 | No | PASS |
| Explicit exact-ID reversion | 300 | 300 | No | PASS |
| Delete, then late turns for both texts | Absent | Absent | No | PASS |
Each case agreed before and after a writer restart. The independent fact,
the second scope and scoped search matched in 5/5. The rejected turns are
counted in the content-free `occupied_add_rejected` diagnostic instead of
being stored. See [operator guidance](../../operations.md#occupied-memory-ids).

On the same machine, the evaluator on `main` plus only the PR #207
evidence commits reproduced the archived `observed.jsonl` case rows byte for
byte (3/5, exit 1). A `python -O` repeat of the guarded run produced
byte-identical output.

## Inputs
- Evaluator SHA-256
  `7f57d16ddbae5f7c78668463530885192f759a3b51214a6f2064c7f5ef48aed7` and
  `tests/test_lifecycle_timeline.py` SHA-256
  `b0a6a3b253d924ee4ab0952c8f0f88277ca10220fca96a1da013b8f4345a7269`,
  both identical to the original run.
- macOS arm64, Python 3.14.0, qdrant-client 1.20.1, embedded Qdrant,
  controlled extraction and embedding. No model calls, real users, paid
  services, host sessions, Server or Cloud collections.

These five deterministic cases show the guard fixes the reproduced
transitions. They do not estimate a failure rate and do not repair records
damaged before the guard.
