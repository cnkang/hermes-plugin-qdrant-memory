# Python 3.15 qualification evidence

This directory stores the raw benchmark sample data referenced by
[`../../../python-315.md`](../../python-315.md).

- `benchmark-python-3.11.json`: 3.11.15, numpy 2.4.6, 5 runs, 500 synthetic
  multilingual memories, 16 in-memory Qdrant queries, seed 42.
- `benchmark-python-3.14.json`: 3.14.11, numpy 2.5.5, same workload.
- `benchmark-python-3.15.json`: 3.15.3, numpy 2.5.5, same workload.
- `ci-audit-30d-summary.json`: 30-day GitHub Actions sample for the three
  repositories; workflow run counts and a capped sample of the latest five
  runs per workflow. Queue and execution times are in seconds; a sample limit
  of 5 runs per workflow means medians are indicative, not population P95s.

All benchmarks use synthetic records generated from a fixed seed and corpus;
no personal memories, credentials, or production Qdrant collections were used.
