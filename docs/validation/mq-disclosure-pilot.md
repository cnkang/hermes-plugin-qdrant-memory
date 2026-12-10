# Progressive disclosure on short atomic memories

## Decision rule set before scoring

Reuse the public MQ final-answer fixture, its archived production top eight and
its full-result baseline. The fixture has eight questions and fourteen records
of 19–123 Unicode code points. This is a development follow-up on known data.

Compare four fixed delivery strategies, in production rank order:

- A delivers the full records, using the existing measured results.
- B delivers up to 48 code points per record and marks incomplete previews.
- C delivers B followed by the complete records for the first three hits.
- D delivers complete records of up to 80 code points, previews longer records
  at 48, and expands the incomplete records among the first three hits.

Each expansion uses a local ordinal bound to the individual search result.
The evaluator replays synthetic ranked rows in memory. Expansion selection is
deterministic and label-blind. One simulated batched request suffices when any
rows are expanded. Real tools may require one call per record. Count all
previews and expansions in the final prompt, including duplicates. Measure
provider prompt/output tokens and generation latency. Real transport, model
tool selection and live authorization are outside this measurement.

Advance a mode for further testing only if it preserves every correct baseline
answer and both explicit abstentions, reduces aggregate model input tokens by
at least 15%, and has zero provider errors. Any further experiment needs an
independent corpus with substantially longer records.

## Result

| Delivery | Correct / 8 | Input tokens | Output tokens | Expanded records | Extra simulated batch calls | Median generation ms |
|---|---:|---:|---:|---:|---:|---:|
| A Full, archived | 8 | 2094 | 172 | 0 | 0 | 993 |
| B Compact | 5 | 2042 | 156 | 0 | 0 | 853 |
| C Compact plus expansion | 6 | 2579 | 188 | 24 | 8 | 910 |
| D Adaptive | 8 | 2335 | 177 | 9 | 6 | 1051 |

None met the advancement gate. B saved 52 input tokens across eight questions
and lost three correct answers. D preserved correctness and used 241 more input
tokens. Keep full delivery for these atomic facts. There were zero provider errors.
All lanes reuse identical rankings. Delivery cannot improve retrieval recall here.
Latency is descriptive and excludes search and transport. Ordinal labels and
repeated previews count toward the prompt. A larger mixed-length workload and
actual model-selected expansion could produce different results.

Reproduce from this checkout with the local environment and model digests in
[the baseline](mq-final-answer-2026-12-10/README.md). Run
`python scripts/evaluate_disclosure.py` with the isolated evaluation Python.
[Machine results](mq-disclosure-results.json) include each final response,
elapsed time, usage and the model and dataset identities.

The scoped store's `get(identifier, scope)` reads the current Qdrant record
and compares its scope payload. A shared client would also need a fresh Owner
grant check at expansion time and the existing deletion and session fences.
This experiment exposes no exact-ID read API.
