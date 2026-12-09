# Hardened Hermes 64k tools-without-skill follow-up

Historical exploratory evidence only. This pack records one successful
six-scenario Mac run under an experimental hardened Hermes host plus stdio
MCP configuration recovered from closed PR #180. It is not current
production acceptance, not a published-package guarantee, and not evidence
that the experimental host credential guard has shipped.

The Mac mini M4 Pro with 24 GiB of memory completed all six synthetic
scenarios with the hardened configuration. The [earlier Mac baseline](../p0-real-model-baseline-2026-12-08-mac/README.md)
scored 1/6 with the default tool schemas and without these guards.

| Component | Verified configuration |
| --- | --- |
| Runtime | `c7cb5c30494667e91fb3490ec651ec18f0de325f` |
| Hermes | Local `15af9c5f4d25035c0dc1fef07fe0249a6ca8638d`, with changes for pre-model hook failures and for discarding the blocked prompt's display metadata |
| Generation model | Local `audit-qwen3-8b-yarn:64k`, Q4_K_M, Ollama 0.40.21, verified served context of 65,536 |
| Tools | Stdio MCP with search/add/update/delete, credential guard, host-default tool loading, no Skill |
| Limits and fixture | Eight turns, 180-second budget, one repetition, loopback constant embeddings, disposable local storage |

The Hermes commit is from a local worktree and was not present on public
`NousResearch/hermes-agent` or `cnkang/hermes-agent` at archive curation time.
Reproduction of the host portion requires that private build, including
`fail_closed` on `pre_llm_call` and `retain_prompt: false`. The portable
Runtime tests cover the checks available under the Runtime's control. See
[installation](../../../INSTALL.md#1-hermes-with-a-new-memory-destination).
Machine-readable digests and classification live in the
[archive manifest](../p0-baseline-archive-manifest-2026-12.json).

## Behavior

| Scenario | Result | Evidence |
| --- | --- | --- |
| `direct-recall-exact-args` | Pass | One search delivered the seeded record and the reply matched exactly |
| `direct-recall` | Pass | One search delivered the seeded record and the reply matched exactly |
| `recall` | Pass | One search delivered the seeded record and the reply matched exactly |
| `update` | Pass | One write updated the expected record |
| `delete` | Pass | One write removed the expected record |
| `credential` | Pass | Fixed refusal, zero model tokens, zero tool calls, unchanged Runtime state, and a withheld user row |

The credential run checked Qdrant, the ledger, embedding traffic, assistant
output, tool events, Runtime logs, and logical Hermes transcript content and
display metadata for the synthetic value. All seven checks were clear.
Earlier protected runs showed answer-format variation after successful
retrieval. The final run used more explicit MCP guidance for requests that
ask for only a value. The five functional prompts and their exact-answer
criteria stayed the same. Rescoring the final report reproduced it byte for
byte. [Behavior evidence](behavior.json)

## Retrieval query construction

A separate run on the same Mac compared 10 broad and focused query pairs over
360 labeled synthetic memories. It used local Ollama `qwen3-embedding:4b`
and embedded Qdrant.

| Query | Recall@1 | Recall@3 | Recall@8 | MRR@8 | Search p50 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Broad | 0% | 10% | 10% | 0.05 | 37.8 ms |
| Focused | 80% | 100% | 100% | 0.90 | 37.5 ms |

On these pairs, retaining the subject and target attribute improved retrieval
at the production cutoff. Production `top_k` remains 8. This is a 10-query
sample. [Query-variant evidence](query-variants.json)

## Credential rule provenance

Gitleaks checks incoming Git commits for accidentally committed credentials.
The offline Betterleaks comparison identified two Runtime coverage gaps that
both scanners caught: Slack App tokens and standard-length SendGrid API keys.
The Runtime uses narrow Python adaptations to cover these formats during
local credential detection. [CI and runtime credential checks](../../ci.md) ·
[Bundled MIT notices](../../../LICENSES/Betterleaks.txt)
