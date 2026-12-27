# Skipping obsolete background prefetch

Baseline: `ac38e4b` (release v0.8.1 has the same provider behavior).
The worker now checks whether a queued recall is obsolete before acquiring the
Runtime lock and again after acquiring it.

Each run holds one active search, queues ten superseded searches for the same
session, two durable events, the latest search for that session and one search for
another session. Embeddings are deterministic fixtures with a simulated 10 ms delay
per query embedding. Storage is real embedded Qdrant and SQLite.

| Measurement | Before | After |
| --- | ---: | ---: |
| Query embeddings per burst, including durable-write deduplication | 17 | 7 |
| Qdrant queries per burst, including durable-write deduplication | 15 | 5 |
| Initial five runs, median drain time | 893.9 ms | 1269.5 ms |
| Additional five alternating pairs, median drain time | 1259.9 ms | 361.5 ms |

The initial sequential comparison was affected by variable machine load; its raw
results are retained in `before.json` and `after.json`. The alternating comparison
in `interleaved.json` provides a better timing comparison. Four of its five pairs
were faster after the change. Final cached content and the two committed durable
events were identical in every run.

Five sequential identical requests still performed five query embeddings in both
versions. Reusing those results would require retaining query identity and cached
data when `queue_prefetch` currently clears the cache, plus checks for revisions,
authorization and external changes. This change does not add that cache.

From the repository root, with this checkout and Hermes on `PYTHONPATH`:

```bash
python -m scripts.benchmark_prefetch_queue --output /tmp/prefetch-after.json
python -m scripts.benchmark_prefetch_queue --help
```

Run the same benchmark on `ac38e4b` to reproduce the baseline.
`interleaved.py` loads the baseline method from Git and alternates it with the
current method; run it from the repository root with the same `PYTHONPATH`.
It refuses to overwrite the saved evidence.
