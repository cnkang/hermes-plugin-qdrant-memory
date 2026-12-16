"""Replay three disclosure strategies against the archived synthetic MQ baseline."""

import hashlib
import json
import math
import sys
from pathlib import Path

import httpx2
from evaluate_final_answers import MODEL, OPTIONS, ask, contexts, grade, model_identity, parse_json

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "docs/validation/mq-final-answer-2026-12-10"


def render(memories, mode):
    """Return delivered rows and the number selected for one simulated expansion."""
    rows = []
    expanded = []
    for index, text in enumerate(memories, 1):
        clipped = len(text) > (80 if mode == "adaptive" else 48)
        shown = text[:48] + "…" if clipped else text
        rows.append(f"[{index}] {shown}")
        if index <= 3 and (mode == "expand" or (mode == "adaptive" and clipped)):
            expanded.append(f"[{index}] {text}")
    return rows + expanded, len(expanded)


def validate_baseline(baseline, queries):
    """Require the full-delivery comparator for every query before any model call."""
    options = baseline.get("options")
    if (
        baseline.get("model") != MODEL
        or options != OPTIONS
        or any(type(options[key]) is not type(value) for key, value in OPTIONS.items())
        or any(
            not isinstance(baseline.get(k), str) or not baseline[k].strip()
            for k in ("digest", "ollama")
        )
    ):
        raise ValueError("Baseline generation environment mismatch")
    seen = set()
    for case in baseline["cases"]:
        if case["lane"] != "full_retrieval":
            continue
        index = case.get("index")
        if type(index) is not int or not 1 <= index <= len(queries) or index in seen:
            raise ValueError("Baseline has invalid or duplicate query index")
        query = queries[index - 1]
        elapsed = case.get("elapsed_ms")
        if (
            "error" in case
            or case.get("category") != query["category"]
            or not isinstance(case.get("final"), str)
            or case.get("correct") is not grade(case["final"], query["expected"])
            or any(
                type(case.get(k)) is not int or case[k] < 0
                for k in ("input_tokens", "output_tokens")
            )
            or type(elapsed) not in (float, int)
            or not math.isfinite(elapsed)
            or elapsed < 0
        ):
            raise ValueError("Baseline has incomplete or inconsistent evidence")
        seen.add(index)
    if len(seen) != len(queries):
        raise ValueError("Baseline missing full-retrieval cases")


def main():
    """Use only the frozen development corpus and the baseline's loopback model."""
    fixture = (ROOT / "tests/quality/final-answer-heldout-v1.json").read_bytes()
    dataset = parse_json(fixture)
    ranking = (ARCHIVE / "main-ranking.json").read_bytes()
    baseline = parse_json((ARCHIVE / "answers.json").read_bytes())
    digest = hashlib.sha256(fixture).hexdigest()
    rows = contexts(dataset, parse_json(ranking), digest)
    if (
        baseline["dataset_sha256"] != digest
        or baseline["ranking_sha256"] != hashlib.sha256(ranking).hexdigest()
    ):
        raise ValueError("Baseline input mismatch")
    validate_baseline(baseline, dataset["queries"])
    modes = ["compact", "expand", "adaptive"]
    cases = []
    with httpx2.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=120) as client:
        if model_identity(client) != (baseline["digest"], baseline["ollama"]):
            raise ValueError("Baseline generation environment mismatch")
        for i, (query, memories) in enumerate(zip(dataset["queries"], rows, strict=True)):
            for mode in modes[i % 3 :] + modes[: i % 3]:
                delivered, count = render(memories, mode)
                case = {"index": i + 1, "mode": mode, "expanded_records": count}
                try:
                    result = ask(client, query["query"], delivered)
                    case.update(result, correct=grade(result["final"], query["expected"]))
                except (httpx2.HTTPError, ValueError, TypeError, KeyError) as exc:
                    case.update(error=type(exc).__name__, correct=False)
                cases.append(case)
    report = {
        key: baseline[key]
        for key in ("dataset_sha256", "ranking_sha256", "model", "digest", "ollama", "options")
    }
    json.dump(dict(report, cases=cases), sys.stdout, ensure_ascii=True, indent=2)
    print()
    return int(any("error" in case for case in cases))


if __name__ == "__main__":
    sys.exit(main())
