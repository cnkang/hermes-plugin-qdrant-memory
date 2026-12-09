# MQ-02: held-out caller-context retrieval (not an Agent acceptance test)

Decision: **B LIMITED OPT-IN for further caller-side trials only; D NO-GO over B in this form; C/E INCOMPLETE (not run)**. No runtime, default, tool wire contract, persisted data or scope changed.

Policies were frozen at 0584b59 before writing the unseen corpus and questions (d14ed78), and before any scoring. No candidate saw labels, a subject column, record IDs, or the corpus. This is an independently held-out **fixture relative to the previous development set**, but both policy and synthetic examples were written by the same evaluator. Backtick project identifiers are overrepresented by design. Forty-eight new memories; 26 unique current questions, 12 projects, 20 answerable, 4 needing two records, 6 with no uniquely applicable answer. Mixed-language cases, topic switches, near names, missing projects, versions, rollback files, historical decisions. Some linguistic and entity families repeat: this is not a sample of production traffic.

A sends the literal current user question. B may copy a single backticked identifier from the immediately preceding same-conversation user turn when the question has an anaphoric cue and no explicit replacement. It preserves current questions without modification otherwise. These two user turns are available to an MCP **caller**, not necessarily to its server. D adds at most one extra search on explicit semicolon-separated clauses and merges scoped results by reciprocal rank. Queries and exact IDs/ranks of every return are in result.json. The original literal query is retained as fallback for missing, ambiguous or switching context; this is not a guarantee against a *wrong but apparently unambiguous* prior turn. Do not use this synthetic heuristic directly for production: provenance, multiple speakers, secret-bearing identifiers and unmarked topic switches need separate safeties and representative validation.

| Independent top-8 request | A raw | B caller-context | D limited split |
|---|---:|---:|---:|
| Hit, 20 answerable | 16/20 | 20/20 | 20/20 |
| Macro Recall@8 | .775 | 1.000 | 1.000 |
| MRR@8 / nDCG@8 | .487 / .547 | .932 / .940 | .932 / .936 |
| All gold IDs delivered, all answerable | 15/20 | 20/20 | 20/20 |
| Both gold IDs, multi-fact only | 1/4 | 4/4 | 4/4 |
| Nonempty irrelevant results, no answer | 6/6 | 6/6 | 6/6 |
| p50 / p95 ms, 26 tasks | 44.05 / 74.58 | 45.38 / 85.92 | 44.84 / 108.17 |
| Local searches | 26 | 26 | 29 |

Single pass, rotated request order, no exclusion. B vs A improves complete ID delivery on five answerable cases, ties on fifteen, regresses on none. Small sample: exact two-sided sign test on the five discordant outcomes gives p=.0625, and similar entity families are not independent domains. Latencies describe one pass with an isolated embedded store and a shared Mac. No model generation, added LLM calls, or generated tokens in any arm; embedding input-token counts not instrumented. This measured *retrieval*, not actual MCP requests or answer faithfulness: model task success, unnecessary search decisions and false-memory usage are **not measured**, not zero. A nonempty return in the no-answer stratum does not establish that an Agent used a false memory.

Native speculative prefetch is a different surface: stock public Hermes 1c99559a57011d49b1e0558066de4b378f4ab93a calls queue_prefetch_all(user_text, session_id=...) at run_agent.py:961; agent/turn_context.py:1096–1106 provides a later turn hook before synchronous prefetch. We did not fill the speculative path with unavailable history. A applies to that text-only request; **native end-to-end and explicit MCP model behavior are NOT RUN in this archive**. C (agent-built queries) must use actual independent host sessions; E (extra LLM rewriting) has no demonstrated need here.

Reproduction (preinstalled project dependencies and local Ollama qwen3-embedding:4b, no download or cloud endpoint):

    PYTHONPATH=. python docs/validation/mq02-heldout/run.py

Measured runner/Runtime f33f149ba50f16662a23dd65ca7bc87b282793c3, SHA-256 dataset f8319f30e2b8081b66aef12dcb479a3229e2e2f1433f051ffb5d075da38d0fb2, Ollama qwen3-embedding:4b digest df5bd2e3c74cd8d069d21dc038f1b359fcdc9458fce1c99bd43c9eb1518ff907, Python 3.14.7 on macOS arm64. Production top_k=8/candidate_k=24, same disposable scope and store for all arms. The runner uses the existing evaluation embedding, validation/scoring helpers and shipped dense Qdrant search. No similarity threshold, stored extension, hidden filter change, rated-model judged success or production data.
