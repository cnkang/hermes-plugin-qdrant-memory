# Temporal correction: identity collision probe

## Development protocol (2026-12-13)

A preliminary three-turn probe on source equivalent to Runtime
`983e432042959e5a67cde7566681645d02e50c66` exposed a stale overwrite after a
correction. This is a regression study, **not** a blind holdout. Freeze the
following cases before running the expanded matrix. Reuse the controlled
extractor and vectors in `tests/test_lifecycle_timeline.py`, real embedded
Qdrant, a disposable Ledger and the ordinary Runtime/tool paths. No network,
production profile, real model, host, grants, or wall-clock latency benchmark.

Each case starts in its own destination. Alice confirms a 300-second Willow
cache TTL, then corrects it to 900 seconds. Keep the same point ID. Also
retain Alice's independent language fact and Bob's own 300-second TTL.
Use day 1 and day 2 of January 2000 as the two synthetic source timestamps.
These are not arbitrary effective-date metadata or proof of historical truth.
The final action arrives after the correction, not necessarily after it in
source time. Capture this distinction and check the result after a restart.

| Case | Final action | Expected Alice result |
| --- | --- | --- |
| replay | Resubmit the identical day-1 event key | 900 at the original ID |
| late | Distinct day-1 turn repeats 300, no replacement intent | 900 at the original ID |
| conflict | Distinct day-3 turn repeats 300, no replacement intent | 900 at the original ID |
| revert | Explicit authorized exact-ID update back to 300 | 300 at the original ID |
| delete | Exact-ID delete; distinct late turns repeat both old and corrected text | Neither version, even after restart |

A conflict may be represented separately, but never as a self-link or
replacement of the corrected point. An unrelated distractor is not evidence
of a stale TTL. Require committed turn events, exact replay versus distinct
event keys, exact tool receipts, the scoped point state, no self-link,
independent facts intact, scoped search with no foreign records, no failed
recovery and restart agreement. Retain every case in the denominator.
Any wrong state fails the study; execution errors are not passing omissions.
Do not infer general semantic retrieval, real task performance, or a safe
production mutation policy from these cases.

## Additional delivery check after review

The identity check alone could miss a second same-scope TTL when both search
and storage returned it. The initial probe allowed a separate conflict; the
additional **delivery** gate requires exactly the expected TTL and ID or
neither version after deletion. This does not prescribe physical deletion
of conflicts. These tiny cases have fewer points than the search limit and
no history filter. An extra visible TTL is not a clean current-only answer.
Recheck both the old and corrected texts under a different ID. Keep the
original target and self-link checks separately visible.
