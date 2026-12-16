"""Offline contracts for replaying the matched disclosure comparison."""

import hashlib
import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "docs/validation/mq-final-answer-2026-12-10"


def runner(monkeypatch):
    """Resolve the runner exactly as a direct script invocation does."""
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return runpy.run_path(str(ROOT / "scripts/evaluate_disclosure.py"))["main"].__globals__


@pytest.mark.parametrize(
    "problem",
    ["model", "missing", "duplicate", "error", "grade", "tokens", "options", "key", "digest"],
)
def test_invalid_archived_baseline_stops_before_generation(tmp_path, monkeypatch, problem):
    """Input digests alone cannot certify a complete, matched control lane."""
    module = runner(monkeypatch)
    data = json.loads((ARCHIVE / "answers.json").read_text(encoding="utf-8"))
    rows = [case for case in data["cases"] if case["lane"] == "full_retrieval"]
    if problem == "model":
        data["model"] = "different"
    elif problem == "missing":
        data["cases"].remove(rows[0])
    elif problem == "duplicate":
        rows[0]["index"] = rows[1]["index"]
    elif problem == "error":
        rows[0]["error"] = "Timeout"
    elif problem == "grade":
        rows[0]["final"] = '{"status":"unknown","values":[]}'
    elif problem == "tokens":
        rows[0]["input_tokens"] = -1
    elif problem == "options":
        data["options"]["temperature"] = False
    elif problem == "digest":
        data["digest"] = None
    raw = json.dumps(data)
    if problem == "key":
        raw = raw.replace('"correct": true', '"correct": false, "correct": true', 1)
    (tmp_path / "answers.json").write_text(raw, encoding="utf-8")
    (tmp_path / "main-ranking.json").write_bytes((ARCHIVE / "main-ranking.json").read_bytes())
    monkeypatch.setitem(module, "ARCHIVE", tmp_path)
    monkeypatch.setattr(module["httpx2"], "Client", lambda **kw: pytest.fail("unexpected client"))
    with pytest.raises(ValueError, match="Baseline|Duplicate"):
        module["main"]()


def test_disclosure_results_replay_with_the_archived_inputs(monkeypatch):
    """Check all recorded final grades and expansion counts without model inference."""
    module = runner(monkeypatch)
    fixture = (ROOT / "tests/quality/final-answer-heldout-v1.json").read_bytes()
    dataset = json.loads(fixture)
    ranking = json.loads((ARCHIVE / "main-ranking.json").read_bytes())
    report = json.loads((ARCHIVE.parent / "mq-disclosure-results.json").read_bytes())
    baseline = json.loads((ARCHIVE / "answers.json").read_bytes())
    assert {k: v for k, v in report.items() if k != "cases"} == {
        k: v for k, v in baseline.items() if k != "cases"
    }
    module["validate_baseline"](baseline, dataset["queries"])
    assert (
        report["ranking_sha256"]
        == hashlib.sha256((ARCHIVE / "main-ranking.json").read_bytes()).hexdigest()
    )
    rows = module["contexts"](dataset, ranking, hashlib.sha256(fixture).hexdigest())
    assert len(report["cases"]) == len(rows) * 3
    assert {(c["index"], c["mode"]) for c in report["cases"]} == {
        (i, mode) for i in range(1, len(rows) + 1) for mode in ("compact", "expand", "adaptive")
    }
    for case in report["cases"]:
        i = case["index"] - 1
        _, expanded = module["render"](rows[i], case["mode"])
        assert expanded == case["expanded_records"]
        assert module["grade"](case["final"], dataset["queries"][i]["expected"]) is case["correct"]
