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
