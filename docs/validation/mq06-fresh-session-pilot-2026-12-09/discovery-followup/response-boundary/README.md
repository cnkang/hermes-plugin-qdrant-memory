# Where did the empty reply appear?

**Archive, not a product fix.** One small live comparison already had an empty
OpenAI-compatible response at the local Ollama HTTP boundary, before Hermes
parsed it. A stock Hermes host also handled a standards-shaped streamed
tool call end to end in a deterministic control. Neither observation can
reconstruct the missing raw responses from the preceding 65,536-context run.
No Runtime, MCP wire contract, Skill or upstream host change is supported.

## What actually ran

The exact host implicated in the earlier pilot was used, not a moving upstream
main: public Hermes `6242671083e953d57b6fa5eb2a7d919773503ae8`, Runtime
`094ed499cfcf66b8468c20f186fac096461b07eb`. All three cases used the same
synthetic question, fixture SHA-256
`655d3d2cb9e021c5d4a124ccf36cba9982d535256bcd88d0682ce43f5d20bfe9`,
eager schemas, no Skill, fresh temporary profile, scoped real embedded store,
real stdio MCP and fixed loopback embeddings. One synthetic matching point and
one foreign point were pre-seeded. There was no natural-write trial here.

| Case | Wire event and post-adapter observation |
| --- | --- |
| Fixed valid streamed tool call | One real scoped search dispatched. A subsequent model request contained the exact known ID and text attached to the matching call ID. Only then did the fixture generate its known answer. Host returned it exactly; no foreign result and no state change. |
| Fixed empty streamed stop | Every response contained zero content and zero tool calls. Zero searches occurred. Host marked `empty_response_exhausted`; CLI exited 0, but no correct answer was delivered. |
| One real capped local request | First, genuine streamed response: **3 JSON frames**, finish reason `stop`, **0 content characters**, no observed reasoning fields or tool-call deltas. Those same SSE bytes went to Hermes; the host retried with no tool result. A synthetic terminal reply stopped the trial, without a second real inference call. Its process exit and output are not model quality evidence. |

[Deterministic wire evidence](controls.json) · [bounded live evidence](capped-live.json).
The live call was loopback-only under Ollama's OpenAI-compatible
`/v1/chat/completions`, **not** the native `/api/chat` response schema. It used
the previously installed `audit-qwen3-8b-yarn:64k` source digest
`18814d18603102f9f39b0132a0319fc7b61f66433a518c9ce2e55aa45fb23303`,
a temporary derivative manifest with `num_ctx=8192`, `num_predict=128`,
and an HTTP cap of 128 output tokens. Effective context was independently
observed as 8,192. Model alias was unloaded and deleted; no downloads or remote
inference. The schema digest matched the earlier eager capture. No model text,
reasoning, private paths, personal records or credentials were archived.

These are **1 positive control, 1 negative control and 1 real provider response**,
not three scored Agent tasks. No population metric or latency/token comparison
is inferred. The real provider output was empty in this case, but the evidence
does not distinguish model generation, Ollama templating and Ollama conversion.
The changed context and output cap prevent attributing the historical 64k
outcome. Preserve the branch and reopen only for a new discriminating example:
e.g. a verified nonempty supported field or valid tool call lost by a stock
adapter, or a resource-appropriate second provider/model with matched inputs.

## Reproduction

Use local dependencies from the parent archive. Run from the exact Runtime SHA
above, with `ARCHIVE` pointing to this folder, `WORK` an empty temporary
directory and `HOST` the **pinned** public Hermes checkout. Patches keep the
existing helper as the single scaffold.

```sh
export PYTHONPATH="$PWD:$PWD/scripts"
cp "$ARCHIVE/../request-probe.py.txt" "$WORK/response-probe.py"
patch "$WORK/response-probe.py" < "$ARCHIVE/controls.patch"
python "$WORK/response-probe.py" "$HOST" "$WORK/controls.json"
# Optional single local inference with the exact preinstalled source, no other runner:
ln -s "$HOST" "$WORK/h"
cp "$WORK/response-probe.py" "$WORK/bounded-probe.py"
patch "$WORK/bounded-probe.py" < "$ARCHIVE/bounded.patch"
python "$ARCHIVE/bind-run.py.txt" "$WORK"
```

The local runner's HTTP DELETE returned success with an empty body. An initial
wrapper attempted to parse that empty acknowledgement after collection and
returned nonzero; explicit `/api/ps` and tag checks confirmed cleanup. The
published wrapper accepts this successful response. No inference retry was made.
