# Explicit-subject pilot (2026-12-09)

This is a **development-only oracle-subject comparison**. Each of 12 synthetic projects (including near-identical names) has two facts. Each query has exactly one gold ID. Inputs and labels were fixed before scoring: prefix the supplied subject plus a colon; leave the question untouched. Synthetic values deliberately repeat across projects: correct record identity matters here; this **cannot measure final-answer correctness**. No conversations, production profiles, network service credentials or online model were used.

Runtime 04c120349c6875506972cfe5dcc8ca8bb1f88b3d; existing evaluator, disposable local Qdrant and local Ollama qwen3-embedding:4b. Run from the repository root with its evaluation dependencies installed:

```sh
D=docs/validation/mq02-explicit-subject
python scripts/evaluate_query_variants.py --corpus "$D/corpus.json" --variants "$D/queries.json" --embedding-url http://127.0.0.1:11434 --output /tmp/mq02-query-rerun.json
```

Production requested depth 8 (not a prefix scored from depth 10); 12 requests per arm per depth, 48 total, candidate pool 24. Diagnostic depth 10 is independent. See result.json for raw measurements, ranks, hashes and environment. English, Chinese and mixed questions; four distinct raw strings, not 12 independent linguistic observations. Single run; request order alternated; latency is not a robust hardware benchmark. No generation, query inference, context assembly, reranker, scope change or write to persistent memory.

| Production metric | Raw | Explicit subject |
|---|---:|---:|
| Recall / hit rate @8 | 10/12 | 12/12 |
| MRR@8 | 0.219 | 0.958 |
| Retrieval p50 / p95 (ms) | 38.19 / 43.37 | 49.48 / 53.96 |

**No default change.** Retrieval p95 rose 24.4% (above the exploratory +20% budget). This comparison measures name availability, not whether a host can safely resolve an ambiguous reference. No held-out confirmation, no-answer, cross-session, multi-fact or task-outcome result; no reason yet to add a second query, drop filters or deploy a rewrite.

**Host boundary:** inspected Hermes commit 1c99559a57. In run_agent.py speculative queue_prefetch_all receives user text and a session ID. agent/turn_context.py notifies on_turn_start with author and previous_message before calling prefetch_all; this does not establish that the speculative queue has the later hook data. Runtime queue_prefetch and prefetch accept query and session_id; they retain scope/generation checks. An explicit MCP search must not assume access to conversation history. A future test should isolate binding an unambiguous subject from same-author, same-session context, preserve exact identifiers and explicit filters, and leave ambiguous/novel turns unchanged. Do not pass a previous message wholesale.

Next confirmation should use unseen entity families and distinct factual answers with a no-answer arm, then measure model delivery and task completion separately. No existing release or host behavior is modified.
