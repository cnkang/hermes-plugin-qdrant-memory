# Retrieval metric definitions

A labeled query has a nonempty set of relevant IDs from the corpus. For top
K, count the intersection of those IDs and the first K results.

| Metric | Per-query definition |
| --- | --- |
| Recall@K | Intersection size divided by the number of relevant IDs. |
| Hit Rate@K | One if the intersection is nonempty, otherwise zero. |
| Precision@K | Intersection size divided by the requested slots. `evaluate.py` uses min(K, corpus size). Shared evaluation uses K. These legacy denominators are preserved. |
| MRR@K | Reciprocal of the first relevant rank through K, or zero if none. Average this across labeled queries. |
| Binary nDCG@K | Sum 1/log2(rank + 1) for each relevant result through K. Divide by the same sum for an ideal ranking with min(K, relevant IDs) matches. |

Aggregate retrieval metrics average per-query values over labeled queries.
Four relevant IDs and one match at rank one give Recall@1 of 0.25 and Hit
Rate@1 of 1. With the first match at rank six, MRR@5 is zero and MRR@10 is
1/6. One relevant result from a one-record corpus gives Precision@5 of 1
using the ordinary evaluator and 0.20 using the shared evaluator.

Metric schema version 2 reports Recall, Hit Rate, Precision, MRR and binary
nDCG at K=1, 3, 5, 8 and 10 where the ranking depth supports the cutoff. The
ordinary and query-variant evaluators make two independent requests: the
production request uses `top_k=8`, and a diagnostic request uses `top_k=10`.
Metrics through K=8 use the actual production-depth result. K=10 metrics use
the diagnostic result. Reports include candidate depth, both latency series,
and a per-query comparison of the production ranking against the diagnostic
ranking's first eight IDs. A top-8 slice of the diagnostic result is not an
actual production-depth measurement.

The ordinary and query-variant legacy `mrr` field remains MRR@10. Ordinary
Precision uses `min(K, corpus size)`; query-variant Precision uses K. Shared
Evaluation preserves its historical depth-10 request, fixed K denominator,
Precision@5, and unqualified `mrr` over the full returned ranking. It also
reports the version-2 cutoffs; those shared results remain depth-10 diagnostic
measurements, not production top-8 requests. The historical Owner lifecycle
scorer has one expected fact per query, so its `recall_at_5` equals Hit Rate@5
and its `mrr` is MRR@5. Production `top_k` defaults to eight.

Ordinary retrieval accepts queries without IDs. Query variants require
unique query IDs. Ordinary retrieval can explicitly set
`allow_abstention: true`. Each empty-label query then contributes to the
abstention count and latency observations. Its top score is observational.
When zero queries have labels, relevance quality is unmeasured. The report
contains null relevance metrics and an empty labeled category map.

Invalid datasets fail before model or collection setup. Duplicate ranked
identities invalidate the evidence. A valid, completed query may return an
empty ranking. For example, a scheduled query with no observation makes the
quality run incomplete even if every observed query matched gold. Incomplete
or invalid evidence cannot pass a quality gate.

For a sorted, nonempty series of N observations, percentile p selects the
one-based rank ceil(p × N / 100). With observations 1 through 20, p50 is
10 and p95 is 19. With 21 observations, p95 is 20. An empty evaluator series
reports null percentiles. Ledger reports only metric series with observations.
The operational p95 correction may lower the published value by one rank.
This is a reporting change and leaves stored samples intact.

## Historical synthetic pilot

[`retrieval-baseline.json`](../retrieval-baseline.json) records the October 6,
2026 synthetic pilot with 12 memories and 12 queries. The current default
fixture has 21 memories and 24 queries. Use the exact historical fixture for
like-for-like comparison. Its source is
`d7ae1c2777c29ff180ecd564823d6f29f234f5fc:tests/fixtures/retrieval.json`.
The fixture SHA-256 is
`a74c4390e09c190a3fb6b4fc5c34aef8f08376952237d8ab1d3e2fc8f9aa028f`.
Verify model identity and execution conditions separately when reproducing
historical latency.
