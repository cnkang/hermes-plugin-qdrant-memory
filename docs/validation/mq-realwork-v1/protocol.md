# Realistic multi-session memory workflows v1

Frozen on 2026-12-16 before any generation. Dataset SHA-256:
`0b9e16da6976eb2eb050c10662fdc4a26860f12b34c726d435c35820c81b370d`
(`dataset.json`). Do not edit the dataset, scoring or lane definitions after
generation; record amendments as a new version.

## Question

Which realistic project workflows fail with public Runtime 0.7.3, and does
current development source change those outcomes?

The suite covers earlier architectural decisions, rejected proposals, a
changed project convention, a verified CI remediation, conflicting facts with
different authority and recency, multi-memory answers, a deleted record, a
temporary instruction, an unverified engineering lesson and a cross-agent
handoff. All text and codes are synthetic.

## Lanes

| Lane | Memory |
| --- | --- |
| A | No external memory. |
| B | Published Runtime `hermes-plugin-qdrant-memory==0.7.3` installed from PyPI. |
| C | Development source from Runtime `main` at `7ac8b4ea4c31b53722fd159cf8539d19719167ff`. |

Use one Python environment per lane, the same local Ollama endpoint and models,
and a fresh temporary embedded Qdrant directory per run. The generation policy
and grader are the unchanged `scripts/evaluate_final_answers.py` helpers
(`qwen3:8b`, temperature 0, seed 41, `num_ctx` 4096, `num_predict` 128). The
embedding model is `qwen3-embedding:4b` with 2560 dimensions. Each lane runs in
its own process; record model, embedding and package provenance before work.

## Procedure

1. In a disposal-safe scope, add all `records` with explicit tool calls.
2. In a second reopened session, replay the first add (must `SKIP` with the
   same ID), apply `updates` by exact ID, delete the listed `deletes` by ID and
   keep `foreign` records in a separate scope.
3. In a third reopened session, verify the corpus contains exactly the expected
   owner records and the foreign records, then issue each case as an
   independent stateless request. For B/C call the public
   `qdrant_memory_search` tool with the question and pass the returned texts to
   the local model. For A pass an empty memory list.
4. For every case retain the returned IDs and texts, required-source hit flags,
   exact answer text, parsed values, forbidden-code hits, token counts,
   retrieval and end-to-end milliseconds, and any error. Preserve every failure
   in the denominator of 12.

No training, prompt tuning, selective retries or production memory is allowed.
Stop with partial journals if the model endpoint is unavailable.

## Scoring

An answer passes only when it parses as one JSON object and equals
`{"status":"answered","values":[...]}` with the exact ordered values, or
`{"status":"unknown","values":[]}` for the two unanswerable cases. Provider or
malformed output counts as false. Also report:

- supported answers correct out of 10 answered cases;
- correct abstention out of 2 unanswerable cases;
- forbidden/stale code appearances (values or prose);
- required-source recall in the top eight, separate from answer correctness;
- input/output tokens, retrieval p50/p95 and end-to-end p50/p95 (nearest-rank
  from `qdrant_memory.quality_metrics.latency_summary`), plus errors.

## Descriptive gates and limits

A descriptive memory signal needs at least four additional exact successes
versus A, all abstentions preserved, no duplicated/foreign records and no lost
correct cases versus B. Even a pass does not change a default or ranking.
This is a controlled explicit-tool harness with one model on one machine; it
does not measure automatic capture, host tool selection, real multi-host
behavior, GUI use, credential revocation or long-running project performance.
Development source is not claimed superior unless it resolves observed failures
without regressions.
