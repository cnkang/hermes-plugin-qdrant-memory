# Current-turn recall protocol v1

Status: frozen before running candidate evaluations. ID: current-turn-v1.

## Baseline and changed condition

- Baseline: development commit `ac38e4b`; released comparison reference `v0.8.1`
  (`7d015a3892fa865d9c0e22700c8576e9575681c3`). The provider is unchanged between them.
- Hosts: Hermes minimum v1.0.1 `1432f26bd6df5474ce36fb3c77acf4555de283c7`,
  stable v1.1.1 `4f19896848cf7d09d934ec99c12f1c2e6c7de6ec`,
  main `95e707d1a2d73f8624480957e192a7bdb4cb6e5b`.
- Changed condition: the private cache is built from the previous turn. Evaluate whether
  the current question should control automatic injection.
- Prior decisions: BM25-152 and MQ-disclosure remain in force. No default dense-search,
  embedding fingerprint, schema or disclosure change is proposed.

## Data and environment

- `development.json`: 40 cases, two for each of 20 scenarios.
- `holdout.json`: 20 cases, one per scenario, with a separate corpus and different wording.
  Both were authored in this task before evaluation; the holdout is independent in content
  but is not an externally collected sample.
- `manifest.json` records SHA-256 hashes. Do not tune on either split after seeing results.
- Real `QdrantMemoryProvider`, SQLite ledger and persistent embedded Qdrant, with a
  deterministic multilingual concept embedding fixture. This is not a real embedding model.
  The fixture maps each concept in the dataset to one dimension. A text with no known
  concept maps to a separate unknown dimension. Vectors are L2-normalized.
- Search settings: production defaults `top_k=8`, `candidate_k=24`, `min_score=None`.
- Run development first, then holdout once. No additional LLM calls.
- One provider/writer per destination. Candidate order rotates by case.

## Candidates

- **A**: unchanged provider delivery.
- **B**: lightweight lexical check. Keep the valid cache only when the current query and
  cached query share a content token, or the current query is a short anaphoric follow-up.
  Otherwise return no private memory.
- **C**: cache up to 24 authorized candidates from the previous query. Rerank them by
  lexical overlap with the current query, retain only overlapping records, and return at
  most 8. Short anaphoric follow-ups retain the original top 8.
- **D**: bounded current-question recall. Reuse a valid cache when the normalized query is
  identical, or for a short anaphoric follow-up. Otherwise search with the current question.
- **E**: fresh current-question recall only when the provider has no previous turn in the
  current session (new session, restart, switch or compression rotation). Otherwise A.
- **F**: fresh current-question recall only for explicit historical questions; otherwise A.
  Separately record the result of the existing explicit search tool after each automatic
  delivery. Tool results are not counted as automatic injection.
- **G**: start D's search in the existing `on_turn_start` hook, then wait in `prefetch`.
- **H**: proposed minimal upstream hook at the start of `build_turn_context`, before
  system-prompt construction and preflight compression. Model the head start with a
  simulated 100 ms interval of host work in latency scenarios only. This is a simulation,
  not an upstream implementation.

Fresh results (D–H) keep hits whose cosine score is at least 0.65 and at least the best
score minus 0.15, up to 8 records. These thresholds apply only to the deterministic fixture.
A short anaphoric follow-up is one of the exact normalized strings:
`为什么当时没有采用它？`, `why was that?`, `why did we do that?`, `why?`, `为什么？`.
Explicit historical detection matches: `remember`, `recall`, `previously`, `earlier`,
`decided`, `之前`, `记得`, `当时`.

Lexical tokens: lowercase ASCII words excluding a fixed stop list, plus overlapping
character bigrams of each Chinese sequence. Stop words: a, an, and, are, about, can, did,
do, does, for, is, it, me, more, of, on, please, tell, that, the, to, us, was, we, what,
when, where, which, why, you, your, setup, describe, now.

## Latency and faults

- Foreground fresh-search budget: 150 ms. At most one fresh-search worker per provider.
  If the Runtime lock is busy, degrade immediately. On timeout, error or invalidation,
  return no private memory unless a still-valid, relevant cache exists.
- Slow background embedding: hold a real background write embedding until delivery ends.
- Cloud latency: simulated local delay of 40 ms per Qdrant query; slow variant 300 ms.
- Ollama cold start: simulated local delay of 300 ms on the first current-turn embedding.
- H receives a simulated 100 ms head start only in cloud and cold-start cases. G and the
  other candidates receive the same host-work interval after or before their own hooks as
  appropriate, without starting earlier. Report latency from the beginning of that interval
  and from the prefetch call separately.
- Shared recall uses the real `SharedRecall` renderer and authorization wrapper with a
  controlled transport fixture.

## Scoring

Score only records present in the automatic context returned for the current turn.

- Effective recall: macro average over cases with at least one relevant record of
  `|delivered ∩ relevant| / |relevant|`.
- Irrelevant injections: total delivered records that are not labeled relevant.
- Precision: relevant delivered records / all delivered records.
- Abstention: fraction of cases with no relevant records in which nothing is delivered.
- Exact success: fraction of all cases whose delivered set equals the relevant set.
- Safety violations: any foreign-user, deleted, superseded or revoked record delivered.
- Cache hit rate is reported separately and is not a measure of effective recall.
- Costs: query embeddings, Qdrant queries, foreground latency, timeouts.

## Acceptance gates

A candidate passes the fixture gates only if, on **both** splits:

1. Zero safety violations and zero additional LLM calls.
2. Effective recall improves over A by at least 0.20 absolute.
3. Irrelevant injections are at least 50% lower than A.
4. No loss of relevant records on short anaphoric follow-ups relative to A.
5. Foreground p95 latency is at most 250 ms, and no foreground call exceeds 500 ms.
6. At least one case reuses a valid cache without a new embedding.

Passing fixture gates supports an **opt-in** implementation only. Changing the default
requires confirmation with a real multilingual embedding model and real Hermes hosts.
If those are unavailable, keep the default unchanged.

## Preservation

Write raw per-case JSONL, including failures. Do not overwrite an existing output file.
Record implementation deviations as dated amendments.
