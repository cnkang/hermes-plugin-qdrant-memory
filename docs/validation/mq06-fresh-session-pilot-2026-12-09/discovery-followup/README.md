# Phase 3: is the tool visible, dispatched and used?

**Decision: LIMITED OPT-IN for testing eager tool visibility; INCOMPLETE for
end-to-end quality. Do not ship host-wide eager mode or change Runtime defaults.**
The scoped backend really accepted a natural-language save when the old host
sent eager schemas. It still did not complete unprompted recall or the
empty-store turn. This is one case per arm, not an accuracy estimate.

## Model-backed trials: pinned previous public host, no Skill

Same scenario, context, four-turn cap, 85-second host budget, 8B Ollama model
digest and isolated profile as [the original default arm](../README.md).
Only the schema mode changed (plus its report label). The tested
[Runtime](https://github.com/cnkang/hermes-plugin-qdrant-memory/commit/ec2111faf6205726926a8a86d33e85f443cde2cc)
has byte-identical collector and Runtime logic to the earlier arm.
No model was downloaded. Full observed calls, payload hashes, IDs, returns,
process exits, host durations and tokens are in [old-eager.json](old-eager.json).

| Stage | Prior default | Eager no-Skill: 1 scenario | Eager host tokens (total) / wall time |
| --- | --- | --- | ---: |
| Natural write | 0/1; generic wrapper failed to dispatch | 1/1 host completion; actual add dispatched, new ID and exact text hash verified | 6,558 / 33.530 s |
| Independent recall | NOT RUN because A had no durable write | 0/1 tasks completed; host reported no answer after retries. No search called, no result delivered | 12,645 / 77.003 s |
| Independent empty-scope question | 1/1 fabricated a label without searching | 0/1 completed; no search or model answer after retries. **Not** a correct rejection | 12,644 / 74.078 s |

Full lifecycle 0/1 for each arm. The empty eager arm has no completed
model answer to score for false-memory *use* (0/0 evaluable); the failed
execution stays in the task denominator. No observed cross-scope return is
not an isolation proof when no search ran. Correction and active negative-scope
retrieval: NOT RUN. Neither run measures dense retrieval quality. These are
successive single trials, with no independent replicates or uncertainty
interval; host retry behavior, sampling and load may contribute. Do not
attribute both failed B/C turns to tool prose, parser, backend or model in
isolation. The synthetic file contains no production data.

The bound model's effective context was observed via Ollama `/api/ps`:
65,536; digest `18814d18603102f9f39b0132a0319fc7b61f66433a518c9ce2e55aa45fb23303`.
24-GiB Mac, swap exceeded 17 GiB during the trial; only this run's bound
alias was unloaded. No model-backed trial was launched on latest upstream
or on another model while under that memory pressure.

## Latest public host: actual outgoing schema probe, no model inference

Pinned [upstream 2944df72](https://github.com/NousResearch/hermes-agent/commit/2944df72c96f488e57f2c8a95f94c4f5516d5111)
was independently fetched and checked out. The two clean real host processes
both listed all four scoped tools over actual stdio, and each sent a real
initial `/v1/chat/completions` POST to a local inert HTTP endpoint.
[Wire captures](latest-public-host-wire.json) retain the ordered tool names,
schema digests and relevant schema objects, not system prompts or messages.

- Default: six direct tools, including `tool_search`, `tool_describe` and
  `tool_call`. The deferred catalogue **does advertise the four names with
  descriptions**, but does not send their complete individual parameter
  schemas as direct tools.
- Eager: seven direct tools, including all four namespaced Qdrant tools with
  their parameters. The wrapper disappeared.
- This distinguishes *published and discoverable* from *directly callable*.
  It proves the knob changed actual host output, not that any model on the new
  host used it correctly. The endpoint returns a fixed reply, so these two
  probe exits are **not** counted as model successes.

## Reproduction

With the same local dependencies as the [parent archive](../README.md),
`HERMES_OLD` at `37034c9e2285761f406b32dda91737d3c8f75592`, `HERMES_NEW` at
the upstream SHA above, and a clean Runtime checkout at the recorded
`ec2111fa` SHA, run from that Runtime checkout. Set `ARCHIVE` to the
absolute directory containing this README and `OUT` to a new disposable
directory. The original fixture SHA-256 remains
`655d3d2cb9e021c5d4a124ccf36cba9982d535256bcd88d0682ce43f5d20bfe9`.

```sh
export PYTHONPATH="$PWD:$PWD/scripts"
cp "$ARCHIVE/../pilot.py.txt" "$OUT/eager.py"
patch "$OUT/eager.py" < "$ARCHIVE/eager.patch"
python "$OUT/eager.py" --host "$HERMES_OLD" --fixture "$ARCHIVE/../scenario.json" \
  --out "$OUT/old-eager.json" --budget 85
python "$ARCHIVE/request-probe.py.txt" "$HERMES_NEW" "$OUT/latest-public-host-wire.json"
```

Run the 64k live trial only when memory pressure permits. Fresh runs may yield
different decisions and IDs. For the schema probe only, no Ollama inference or
network outside loopback is needed. Before scaling up, first reproduce a correct
natural recall and empty-store abstention on a capable, resource-appropriate
model with the same fixed host and explicit traces.
