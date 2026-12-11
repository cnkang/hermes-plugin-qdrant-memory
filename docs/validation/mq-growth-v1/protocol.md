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
