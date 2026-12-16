"""Summarize frozen mq-realwork-v1 journals without running inference."""

import hashlib
import json
import sys
from pathlib import Path

from qdrant_memory.quality_metrics import latency_summary

HERE = Path(__file__).with_name("dataset.json")


def parse_row(raw):
    """Reject malformed journal lines and duplicate keys."""
    value = json.loads(raw, object_pairs_hook=lambda pairs: _unique(pairs))
    if not isinstance(value, dict):
        raise ValueError("Journal row must be an object")
    return value


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate journal key")
    return result


def answer_status(final):
    """Classify a generated final answer without guessing intent."""
    try:
        value = json.loads(final)
    except (TypeError, ValueError):
        return "malformed"
    if isinstance(value, dict) and value.get("status") in ("answered", "unknown"):
        return value["status"]
    return "invalid"


def summarize(lane, rows, dataset):
    """Validate provenance and denominator rules, then compute lane outcomes."""
    if not rows or rows[0].get("lane") != lane or not rows[0].get("provenance"):
        raise ValueError("Missing lane provenance row")
    expected_digest = hashlib.sha256(HERE.read_bytes()).hexdigest()
    if rows[0].get("dataset_sha256") != expected_digest:
        raise ValueError("Dataset digest mismatch")
    replay = [row for row in rows if "replay" in row]
    corpus = [row for row in rows if "exact_corpus" in row]
    if lane == "A":
        if replay or corpus:
            raise ValueError("No-memory lane must not emit state rows")
    elif len(replay) != 1 or len(corpus) != 1:
        raise ValueError("Memory lanes require one replay and one corpus row")
    cases = [row for row in rows if "case" in row]
    by_case = {}
    for row in cases:
        case = row["case"]
        if type(case) is not int or case in by_case:
            raise ValueError("Case positions must be unique integers")
        by_case[case] = row
    scheduled = dataset["cases"]
    if set(by_case) != {case["id"] for case in scheduled}:
        raise ValueError("Incomplete or unexpected case positions")
    wins, omissions, wrong, unsupported, forbidden, required_hit = [], [], [], [], {}, []
    answered_total = abstain_total = 0
    answered_correct = abstain_correct = 0
    for case in scheduled:
        row = by_case[case["id"]]
        expected = case["expected"]
        if expected:
            answered_total += 1
        else:
            abstain_total += 1
        if "error" in row:
            if expected:
                omissions.append(case["id"])
            else:
                unsupported.append(case["id"])
            continue
        if not isinstance(row.get("correct"), bool) or row.get("expected") != expected:
            raise ValueError("Case expectation mismatch")
        status = answer_status(row.get("final", ""))
        if row["correct"]:
            wins.append(case["id"])
            if expected:
                answered_correct += 1
            else:
                abstain_correct += 1
        elif not expected:
            unsupported.append(case["id"])
        elif status == "unknown":
            omissions.append(case["id"])
        else:
            wrong.append(case["id"])
        if row.get("forbidden_hits"):
            forbidden[str(case["id"])] = row["forbidden_hits"]
        if lane != "A" and case["required"]:
            required_hit.append(bool(row.get("required_hit")))
    completed = [row for row in cases if "error" not in row]
    retrieval = [row["retrieval_ms"] for row in cases if row.get("retrieval_ms") is not None]
    totals = [row["total_ms"] for row in completed if isinstance(row.get("total_ms"), (int, float))]
    return {
        "lane": lane,
        "provenance": rows[0],
        "replay": replay[0] if replay else None,
        "exact_corpus": corpus[0]["exact_corpus"] if corpus else None,
        "scheduled": len(scheduled),
        "complete": len(completed),
        "errors": len(cases) - len(completed),
        "wins": wins,
        "exact": len(wins),
        "answered": f"{answered_correct}/{answered_total}",
        "abstention": f"{abstain_correct}/{abstain_total}",
        "omissions": omissions,
        "wrong": wrong,
        "unsupported_claims": unsupported,
        "forbidden_hits": forbidden,
        "required_sources": f"{sum(required_hit)}/{len(required_hit)}" if required_hit else None,
        "input_tokens": sum(row.get("input_tokens", 0) for row in completed),
        "output_tokens": sum(row.get("output_tokens", 0) for row in completed),
        "retrieval_ms": latency_summary(retrieval),
        "total_ms": latency_summary(totals),
    }


def main(paths):
    """Print one summary JSON object per provided lane journal."""
    dataset = json.loads(HERE.read_text(encoding="utf-8"))
    for path in paths:
        lane = Path(path).stem
        rows = [parse_row(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]
        print(json.dumps(summarize(lane, rows, dataset), ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
