# Temporal correction probe: two durable failures

This [development protocol](protocol.md) checks a specific state transition:
an existing value was updated in place, then an older value arrived again.
The [initial result](initial.jsonl) and the [review-strengthened
result](observed.jsonl) have the same outcomes. Both commands exited **1**.

| Case | Expected value (seconds) | Recovered | Self-link | Result |
| --- | ---: | ---: | --- | --- |
| Exact replay | 900 | 900 | No | PASS |
| Previously unseen older turn | 900 | 300 | Yes | FAIL |
| Newer turn without replacement intent | 900 | 300 | Yes | FAIL |
| Explicit exact-ID reversion | 300 | 300 | No | PASS |
| Delete, then late turns for both texts | Absent | Absent | No | PASS |

All five cases completed. Each case agreed before and after a writer restart.
The independent fact and the second scope stayed intact in 5/5. Scoped search
matched the stored state in 5/5, including both wrong outcomes. The six
extra-ID tests separately inject stale or duplicate visible TTL rows into a
disposable store. Four of six escaped the original gate; none passed the
stronger delivery check. These controls are not additional task cases.

## Diagnosis and decision

The controlled relation model reports a conflict, not a replacement. In
`qdrant_memory/dedupe.py`, the conflict yields ADD and a link to the current
point. In `Runtime._prepare_candidates`, the original text generates the same
point ID used before the correction. The upsert overwrites that point and
links it to itself. This is not a failure of exact event replay. Ignoring
all later turns or trusting arrival order would not solve both failures.

**No production change here.** Before adopting a fix, test how a non-replacing
ADD handles an occupied ID without replacing a corrected fact or making the
conflict invisible to operators. Require the same five controls, real host
replacement evidence, explicit add/update and Owner authorization checks,
bounded retry, crash recovery, deletion and replay. Preserve existing IDs,
permissions and intentional reversion. Review changed behavior independently.

## Reproduction

- The commit SHAs below are from the original PR #207 history (head
  `174574f2663a520ffbecb523f2dbca5d5b6124aa`), recorded before the branch was
  rebased onto a newer `main`. The SHA-256 digests identify the evaluated inputs.
- Runtime base: `983e432042959e5a67cde7566681645d02e50c66`.
- Protocol: `c4f54a307fc1fe6b87bf8562e4c5ce2c3ba1f9bd`.
- Initial evaluator: `69a408101cead113dd609fd4289511252c72bc88`.
- Reviewed evaluator: `5ce538234ffa437d0df147008cc734762442cb48`.
- Synthetic inputs are constants in the reviewed script (SHA-256
  `7f57d16ddbae5f7c78668463530885192f759a3b51214a6f2064c7f5ef48aed7`)
  and `tests/test_lifecycle_timeline.py` (SHA-256
  `b0a6a3b253d924ee4ab0952c8f0f88277ca10220fca96a1da013b8f4345a7269`).
- macOS arm64, Python 3.14.7, qdrant-client 1.20.1, controlled extraction
  and embedding. No model calls, real users, paid services or host sessions.

From a clean source checkout with the [test environment](../../development.md):

```sh
python -m pytest -q tests/test_temporal_correction.py
python -m scripts.evaluate_temporal_correction
```

The tests check the evaluator and its controls, not a claim of healthy
Runtime behavior. The second command prints a version header and one JSON
line per case. A failed case or an execution error returns nonzero. Repeating
the second command with `python -O` produced byte-identical output.
These deterministic cases are not estimates of a population failure rate.
