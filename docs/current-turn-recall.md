# Optional current-turn recall

By default, Hermes Native automatic recall returns the private memory that was
prepared at the end of the previous turn. A new session, a restart or a change of
topic can therefore receive no memory or memory about the previous question.

Development based on `ac38e4b` adds an opt-in mode that searches for the current
question. It is disabled unless the operator enables it in `qdrant-memory.json`:

```json
{
  "search": {
    "current_turn": {
      "enabled": true,
      "timeout_seconds": 0.5,
      "min_score": 0.65
    }
  }
}
```

`min_score` is required and must be calibrated for the operator's embedding model
and data. The value above is an example from a synthetic fixture. This mode supports
Cosine distance. It returns records at or above that threshold and within 0.15 of
the best returned score, up to the existing `search.top_k`. Explicit memory search
retains its existing ranking and thresholds.

The mode reuses a valid cache when the normalized current question equals the cached
question. It also reuses a valid cache for a small set of short follow-ups:
`为什么当时没有采用它？`, `why was that?`, `why did we do that?`, `why?` and `为什么？`.
Other questions perform one scoped search. No additional language-model call is made.
Each fresh search sends the current question to the configured embedding service,
which can increase embedding usage and cost.

`timeout_seconds` defaults to 0.5 and must be greater than 0 and at most 2.
Only one current-turn search runs per provider at a time. If the Runtime is writing
or extracting, the search returns no private memory. If the wait expires, the caller
continues without private memory; the underlying request may continue until its
service timeout, and its late result is discarded. The existing explicit
`qdrant_memory_search` tool remains available, although it still waits for the
Runtime lock when background work holds it.

Delivery retains session, scope, generation, revision and Native Owner authorization
checks. Shared recall continues to check its grants on every request. The option
requires no storage migration and does not change embedding fingerprints. Remove
the option or set `enabled` to `false` to restore the default behavior.

See the [frozen experiment](validation/current-turn-v1/README.md) and the
[Phase 7 validation summary](validation/phase7-validation-summary.md) for
results and limitations. The 5 `F-combined` regressions (`NC035/036/037/038/040`)
observed on frozen `0c4571e` were fixed in `f85a5a7` (PR `#267`) and matched
`D-current-turn` on both the 110-scenario fixture re-evaluation and the Qdrant
Cloud natural-conversation run (`53031003822`). This feature remains
**experimental and default-OFF** (published Runtime is `0.8.1`; no `0.9.0`
release has been published).
