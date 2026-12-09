# Admission development screen, December 9, 2026

This is an extraction-only diagnostic, not a release gate or a measurement of
durable writes, agent task success, or retrieval. No Qdrant collection, live
Hermes profile, or external service was used. The Runtime v0.7.3 release
(`62cf418f3de3ab59dd93989eb5f5c40131317605`) and baseline main
(`04c120349c6875506972cfe5dcc8ca8bb1f88b3d`) have identical
`qdrant_memory/extraction.py` (Git blob
`eb4840e40fa0962d165bb6bb6a24f3ee6363e1d3`). We did not independently
install or run the released artifact; the shipped arm uses the main prompt.

## Protocol

Four cases were selected from the existing development set before inference:
permanent preference (a01), temporary request (a05), tentative plan (e05),
and negated constraint (g04). Two should save, two should skip. No independent
held-out examples were queried; do not tune from this sample and call it held-out.
Same structured schema, inputs, case order, 384 output-token cap, temperature 0,
unspecified seed, and unmodified existing candidate-v1 prompt. No new prompts.
The model was local Ollama 0.40.21, `qwen3:8b` digest
`500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41`,
observed active context capacity 40960, Apple M4 Pro / arm64, macOS 27.2.1.
One sequential run per arm, shipped first; cold/warm startup was not controlled.
Per-arm timings include all requests and must not be interpreted as a latency A/B.

From Runtime commit `42715c4cf063f5eb08e8310731ae1a7baaaff087` with existing
test dependencies and the already-installed loopback model, use a disposable
HOME and the following commands. Each evaluator returns nonzero for an
incomplete arm but still writes the evidence file.

```sh
export OUT="$(mktemp -d)"
python - <<'PY'
import json, os
from pathlib import Path
data = json.loads(Path("tests/quality/memory-policy-v2.json").read_bytes())
by_id = {row["id"]: row for row in data["cases"]}
data["cases"] = [by_id[i] for i in ("a01", "a05", "e05", "g04")]
data["version"] = "mq04-dev-screen-2026-12-09"
data.pop("description", None)
(Path(os.environ["OUT"]) / "pilot.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
PY
python scripts/evaluate_lifecycle.py --dataset "$OUT/pilot.json" --model qwen3:8b --max-output-tokens 384 --output "$OUT/shipped.json"
python scripts/evaluate_lifecycle.py --dataset "$OUT/pilot.json" --model qwen3:8b --max-output-tokens 384 --instructions tests/quality/prompts/extraction-candidate-v1.txt --output "$OUT/candidate.json"
```

The reports contain only this synthetic development screen. They record individual
outcomes, prompt/schema/data hashes, provider failures and denominators. The
reported shipped instructions hash covers the implementation of the extractor;
the candidate hash covers its instruction text. Do not compare those hashes
as if computed over the same representation.

## Results and decision

| Arm | Valid responses | a01 save | a05 skip | e05 skip | g04 save, negated | Precision / recall / false-memory rate |
| --- | ---: | --- | --- | --- | --- | --- |
| Shipped | 3/4 | Correct | Truncated, not a valid rejection | Correct | Missed, emitted no row | Not scored |
| Candidate v1 | 4/4 | Correct | Correct | Correct | Correct | 2/2; 2/2; 0/2 |

Manual review of g04: the candidate preserved the ban on sending memory content
to external telemetry. The shipped arm returned no fact. A single pair, especially
with an incomplete control, cannot establish a general gain; do not calculate
a comparative delta. The choice remains **INCOMPLETE; no default change**.
Before an independent confirmation run, calibrate a sufficient shared token cap
using development data only. Freeze the candidate and budget, counterbalance arm
order, and repeat both arms on untouched independent cases. Do not discard failed
requests or silently retry one arm.
