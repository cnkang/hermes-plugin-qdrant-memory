# MQ longitudinal embedded-storage pilot

## Frozen protocol

Use Runtime 13e9f479389251dae2dde8267ee887868fc343a0, the committed
retrieval-scale-v1 memories in file order and the controlled timeline
extractor and embedder. Add the first 100 then the remaining 260 records to
one temporary writer destination, alternating between two synthetic users.
This samples incremental write latency at two corpus sizes. The controlled
embedder deliberately isolates lifecycle behavior from semantic search quality.

Track one Willow cache TTL in the first scope. Record 300 seconds in session
one, correct it to 900 in session two, then delete and replay its original
event in session three. Close and reopen both stores between sessions. At
each populated checkpoint require the current text exactly, stable point
identity after correction, an empty read in the other scope, and unchanged
counts after duplicate explicit writes. After deletion and replay require an
absent point and empty sentinel search. Check both scopes' full counts after
each restart. Recovery must report zero failures.

Report nearest-rank p50/p95 individual explicit write latencies per growth
interval and live ledger and embedded data file sizes. Report separate
reload/recovery wall times. These are descriptive observations with no speed
or capacity threshold. One failed invariant fails the run. An incomplete run
has no passing result. Run once on disposable embedded storage, with no
network or real models. This pilot measures deterministic state across
sessions. Task benefit, model recall, crash survival and server scalability
need separate evidence.

## Amendment after initial execution

The first run at 6609b2e stopped at the first populated checkpoint
(`ValueError: initial sentinel`). The default search limit is eight with no
minimum similarity. Diagnostic inspection found the correct record at rank
one with score 1 and seven authorized distractors at score 0. All eight
results in the other scope belonged to that scope. Keep v1 incomplete.

Before rerunning, narrow the endpoint to scoped data integrity. Require the
current sentinel at rank one, no stale sentinel anywhere in either result
list, no sentinel in the other scope and exact scope metadata on every hit.
After deletion require absence of both versions and the sentinel ID.
Retain all counts, duplicate, identity and restart gates. This amendment
allows legitimate distractors from the same scope. It does not evaluate
abstention or change production search thresholds.

## Observed result

The amended run at 99bbb91 passed all three sessions. The first 100 explicit
writes took 1.41 ms at p95. The next 260 took 3.671 ms at p95. Both values
come from a single growing collection on the same machine. SQLite live file
sizes include journals and can shrink on close. The first session timings
include initial collection creation. See [checkpoint observations](amended.jsonl).

## Verification after the archived run

The current evaluator also pins the ordered input texts independently of checkout
line endings, compares every stored text and its user/agent scope with the
fixture at each checkpoint, and checks the committed event keys on replay.
These additional checks do not retroactively qualify the archived run.
Replaying the same committed event tests idempotency, not the separate case
of a previously unseen late event. For the original measurements, check out
`99bbb91`; for the stronger checks, use the current evaluator.

Run from the repository root in the repository test environment:

```sh
python -m scripts.evaluate_timeline_growth
```
