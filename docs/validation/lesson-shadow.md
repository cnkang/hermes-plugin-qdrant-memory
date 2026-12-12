# Engineering lesson shadow experiment

This developer command compares a proposed lesson with a separately supplied,
operator-controlled evidence bundle for a single claim. Use synthetic inputs.
The host must establish the origin and context of each artifact before handing
it to the evaluator. Never derive the host bundle or its path from model output.
The evaluator cannot authenticate a file, inspect a remote CI service or establish
what a command proves. A host-confirmed match is a diagnostic result only.

From the repository root, prepare a synthetic host bundle and submit the
candidate separately. The following example replays the frozen contract fixture.

```sh
stage=$(mktemp -d)
jq '{context, artifacts: {confirmation: .artifacts.confirmation}}' \
  tests/quality/lesson-evidence-v1.json > "$stage/host.json"
jq '{lesson, refs: ["confirmation"]}' tests/quality/lesson-evidence-v1.json | \
  python -B -m scripts.shadow_lesson --host-bundle "$stage/host.json"
```

Expected output is `{"purpose": "qdrant-memory.lesson", "shadow_decision": "match"}`.
A matching candidate must retain the entire confirmed text. A host-classified
contradiction in the current project and revision requires review even if
the candidate omits or invents citations. Invalid or sensitive inputs are
rejected first. A CI pass alone cannot confirm a recommendation.
The command screens inputs with the existing credential detector. It emits only
the purpose and decision. It has no loader in the Runtime, store, ledger,
model call, configuration switch or network client. The caller controls input
files, shell history and any host transcripts.

Run `python -m pytest -q tests/test_lesson_evidence_contract.py` for the fixture
and isolated CLI checks. A real adapter would still need authenticated event
provenance, privacy review and independently evaluated lesson quality. Keep
production admission disabled.
