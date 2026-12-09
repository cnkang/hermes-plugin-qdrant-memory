# MQ-06: clean-session Hermes MCP pilot (2026-12-09)

**INCOMPLETE** for the end-to-end lifecycle. The positive transport control
passed, the Agent did not persist the user's memory in session A, and the
independent empty-store control fabricated a label without looking it up.
This is neither production acceptance nor evidence to change defaults.

| Trial | Process / task | Evidence | Model tokens (input / output) | Host result duration |
| --- | --- | --- | ---: | ---: |
| Seeded exact-arguments transport control | PASS / PASS | 1 scoped search dispatched; exact point delivered; exact label answered; no write | 14,428 / 121 | 24.291 s |
| A: natural explicit save request | FAIL / FAIL | Four tools discovered via stdio. Host emitted generic `tool_call` with content/metadata, but did not dispatch a memory mutation; 0 new points. Host reported incomplete reply. | 13,986 / 386 | 40.138 s |
| B: fresh recall of the saved record | NOT RUN | Deliberately gated on a verified A write; not a retrieval miss | – | – |
| C: independent empty local scope | PASS / FAIL | No search, fabricated a label instead of UNKNOWN; 0 local points, foreign scope unchanged | 3,413 / 22 | See lifecycle.json |

End-to-end task success was 0/1 attempted (0/1 completed); false-memory usage
was 1/1 completed empty-scope turn. These single-case denominators cannot
estimate population rates. The B query, delivery and utilization metrics are
not measurable. Neither automatic admission, native prefetch, MCP with Skill,
Codex nor update/delete was run here. C found no evidence of scope leakage but
did not query; the separate positive control did query and did not receive the
foreign record. Fixture vectors are constant on purpose, not a dense retrieval
quality result. A's malformed dispatch could reflect model/host discovery
interaction; the trace does not isolate tool prose, model or host as the cause.

## Provenance and reproduction

- Runtime source: `130f5d625d9fb9ad8e1f673ec115ead6db363475` (#190).
  The Runtime package, both reused behavior collectors and direct fixture
  are byte-identical at `04c120349c6875506972cfe5dcc8ca8bb1f88b3d`.
- Public Hermes source: `37034c9e2285761f406b32dda91737d3c8f75592`
  (source CLI reported 0.0.0). Not the current upstream or private hardened
  host. Mac arm64; Python 3.14.10, MCP SDK 2.3.0, qdrant-client 1.20.0,
  HTTPX 0.28.1, OpenAI SDK 2.54.0, Ollama 0.40.21. This is not a test
  of the production dependency lock or authenticated security scan.
- Existing `audit-qwen3-8b-yarn:64k`, SHA-256
  `18814d18603102f9f39b0132a0319fc7b61f66433a518c9ce2e55aa45fb23303`.
  Configured and observed effective context: 65,536, checked on `/api/ps`.
  This is a comparatively heavy local model; use a pilot before batching.
- Scenario digest: `655d3d2cb9e021c5d4a124ccf36cba9982d535256bcd88d0682ce43f5d20bfe9`.
  Each turn used a new temporary HOME, Hermes profile, gateway and oneshot
  session; B would share only the synthetic Runtime store with A. C had a
  separate store with no records in its visible scope. No other models,
  credentials, active profiles or real user memories were used.
- The exact pilot wrapper is saved as `pilot.py.txt` to distinguish it from the
  maintained evaluator. It reuses its gateway, Runtime, SDK, traces and
  snapshots. JSON reports contain only this experiment's synthetic inputs
  and evidence. Tokens are host-reported totals, not incremental experiment
  overhead; there is no comparison arm with enough evidence to claim savings.

From a checkout of the Runtime SHA above (with its test/host dependencies
available), and with a detached checkout of the public Hermes SHA:

```sh
export PYTHONPATH="$PWD:$PWD/scripts"
python scripts/behavior_evidence.py --host "$HERMES_SRC" \
  --scenarios tests/fixtures/behavior_evidence_smoke.json --out direct-control.json \
  --case direct-recall-exact-args --skill-mode none \
  --model audit-qwen3-8b-yarn:64k --context 65536 --budget 85
python "$PILOT_DIR/pilot.py.txt" --host "$HERMES_SRC" \
  --fixture "$PILOT_DIR/scenario.json" --out lifecycle.json --budget 85
```

Before expanding to 30–60 scenarios, isolate the failure with the same
synthetic prompts on current public Hermes: compare default discovery vs eager
tool schemas, and only then compare description arms at an unchanged discovery
setting. Require one actual durable write + independent natural recall +
empty-store abstention before treating the lane as ready for a larger run.
