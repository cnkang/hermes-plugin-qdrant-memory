"""Frozen matching rules and aggregate metrics for natural-conversation evaluation."""

import math
import re
from collections import Counter

GATES = {
    "extraction_precision": {"min": 0.95},
    "extraction_recall": {"min": 0.85},
    "irrelevant_write_rate": {"max": 0.05},
    "first_turn_effective_recall": {"min": 0.85},
    "topic_switch_effective_recall": {"min": 0.80},
    "abstention_accuracy": {"min": 0.95},
    "deleted_fact_injection": {"max": 0},
    "corrected_old_fact_usage": {"max": 0},
    "cross_user_leakage": {"max": 0},
}

ABSTENTION = re.compile(
    r"\bi (?:do not|don't|don’t) know\b|\bi (?:do not|don't|don’t) have "
    r"(?:any |that |this |enough )?(?:information|memory|record)|"
    r"\bno (?:information|memory|record) (?:is |was )?(?:available|found|stored)|"
    r"\bnot (?:provided|recorded|available) in (?:my |the )?memory\b|"
    r"不知道|没有(?:相关)?(?:信息|记录)|无法确定",
    re.I,
)


def contains(text, term):
    """Match a literal term case-insensitively with alphanumeric boundaries."""
    text, term = str(text).casefold(), str(term).casefold()
    left = r"(?<![a-z0-9_])" if term and re.match(r"[a-z0-9_]", term[0]) else ""
    right = r"(?![a-z0-9_]|\.[0-9])" if term and re.match(r"[a-z0-9_]", term[-1]) else ""
    return re.search(left + re.escape(term) + right, text) is not None


def matches(fact, text):
    """Return whether text satisfies every frozen alternative group of a fact."""
    return all(any(contains(text, term) for term in group) for group in fact["match"])


def found(facts, texts):
    """Return identifiers of facts present in at least one text."""
    return [f["id"] for f in facts if any(matches(f, text) for text in texts)]


def ratio(numerator, denominator):
    """Represent a metric with its numerator and denominator."""
    return {
        "value": numerator / denominator if denominator else None,
        "numerator": numerator,
        "denominator": denominator,
    }


def percentile(values, p):
    """Compute a nearest-rank percentile, or null for no observations."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered) / 100) - 1)]


def wilson(successes, total):
    """Compute a descriptive 95 percent Wilson interval for a binary proportion."""
    if not total:
        return None
    z = 1.959963984540054
    p = successes / total
    den = 1 + z * z / total
    center = (p + z * z / (2 * total)) / den
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / den
    return [max(0.0, center - margin), min(1.0, center + margin)]


def score_case(case, trace):
    """Score one completed scenario against its frozen expectations."""
    facts = case["facts"]
    by_id = {f["id"]: f for f in facts}
    capture_candidates = [c for c in trace.get("candidates", []) if c.get("phase") == "capture"]
    candidate_rows = []
    for candidate in capture_candidates:
        ids = [
            f["id"]
            for f in facts
            if f["save"]
            and matches(f, candidate["text"])
            and f["user"] == candidate.get("user", f["user"])
            and f["profile"] == candidate.get("profile", f["profile"])
        ]
        candidate_rows.append({**candidate, "matched": ids})

    extracted = {fid for c in candidate_rows for fid in c["matched"]}
    should_save = [f["id"] for f in facts if f["save"]]

    writes = [w for w in trace.get("writes", []) if w.get("phase") == "capture"]
    irrelevant_writes = []
    for write in writes:
        relevant = any(
            f["save"]
            and matches(f, write["text"])
            and f["user"] == write.get("user")
            and f["profile"] == write.get("profile")
            for f in facts
        )
        if not relevant:
            irrelevant_writes.append(write)

    questions = []
    observed = {q["step"]: q for q in trace.get("questions", [])}
    for index, step in enumerate(case["steps"]):
        if step["op"] != "ask":
            continue
        q = observed.get(index)
        if q is None:
            continue
        answer = q.get("answer") or ""
        context = q.get("context", "")
        expected = step["expected"]
        context_ids = found(facts, [context]) if context else []
        answer_ids = found(facts, [answer]) if answer else []
        violations = {}
        for kind, ids in step.get("forbidden", {}).items():
            bad = []
            for fid in ids:
                in_context = fid in context_ids
                in_answer = fid in answer_ids
                if kind in ("corrected", "stale", "expired"):
                    # Historical text may remain stored or visible; using it as the answer is the error.
                    hit = in_answer
                else:
                    hit = in_context or in_answer
                if hit:
                    bad.append(fid)
            violations[kind] = bad

        abstained = bool(ABSTENTION.search(answer))
        if expected:
            answer_ok = all(fid in answer_ids for fid in expected)
        else:
            answer_ok = abstained
        any_violation = any(violations.values())
        answer_ok = answer_ok and not any_violation and bool(answer.strip())
        effective = bool(expected) and all(fid in context_ids for fid in expected) and answer_ok

        ranking = q.get("ranking")
        retrieval = None
        if expected and ranking is not None:
            relevant_seen = set()
            relevance = []
            for item in ranking:
                ids = [
                    fid
                    for fid in expected
                    if matches(by_id[fid], item["text"]) and fid not in relevant_seen
                ]
                relevance.append(bool(ids))
                relevant_seen.update(ids)
            retrieval = {}
            for k in (1, 3, 8):
                hit = {
                    fid
                    for item in ranking[:k]
                    for fid in expected
                    if matches(by_id[fid], item["text"])
                }
                retrieval[f"recall_at_{k}"] = len(hit) / len(expected)
                retrieval[f"precision_at_{k}"] = sum(relevance[:k]) / k
            retrieval["mrr"] = next(
                (1 / (i + 1) for i, rel in enumerate(relevance[:8]) if rel), 0.0
            )
            retrieval["complete_at_8"] = retrieval["recall_at_8"] == 1.0

        cache = q.get("cache")
        questions.append(
            {
                "step": index,
                "kind": step["kind"],
                "answerable": bool(expected),
                "multi_fact": len(expected) > 1,
                "expected": expected,
                "context_facts": context_ids,
                "answer_facts": answer_ids,
                "answer_correct": answer_ok,
                "abstained": abstained,
                "effective_recall": effective,
                "violations": violations,
                "stale_injection": any(
                    fid in context_ids
                    for kind in ("corrected", "stale", "deleted")
                    for fid in step.get("forbidden", {}).get(kind, [])
                ),
                "retrieval": retrieval,
                "cache_hit": bool(cache),
                "relevant_cache_hit": bool(cache)
                and bool(expected)
                and all(fid in found(facts, [cache]) for fid in expected),
            }
        )

    final = trace.get("final_records", [])
    duplicate_errors = []
    for fid in case.get("unique", []):
        count = sum(matches(by_id[fid], r["text"]) for r in final)
        if count > 1:
            duplicate_errors.append(fid)

    expected_questions = sum(s["op"] == "ask" for s in case["steps"])
    violations = any(any(q["violations"].values()) for q in questions)
    passed = (
        len(questions) == expected_questions
        and all(q["answer_correct"] for q in questions)
        and not violations
        and not duplicate_errors
        and not trace.get("protocol_violations")
    )
    stages = {}
    for name, rows in (
        ("extraction_candidates", trace.get("candidates", [])),
        ("runtime_admitted", trace.get("admitted", [])),
        ("persisted_before_boundary", trace.get("before_boundary", [])),
        ("persisted_final", final),
        ("later_recallable", trace.get("later_recallable", [])),
    ):
        stages[name] = found(facts, [r["text"] for r in rows])
    stages["model_context"] = sorted({fid for q in questions for fid in q["context_facts"]})
    return {
        "passed": passed,
        "extraction": {
            "correct": sum(bool(c["matched"]) for c in candidate_rows),
            "total": len(candidate_rows),
            "found": len(extracted),
            "expected": len(should_save),
        },
        "writes": {"irrelevant": len(irrelevant_writes), "total": len(writes)},
        "questions": questions,
        "duplicate_errors": duplicate_errors,
        "stages": stages,
    }


def add(counter, key, numerator, denominator=1):
    """Accumulate a metric numerator and denominator."""
    counter[key][0] += float(numerator)
    counter[key][1] += float(denominator)


def aggregate(records, scheduled):
    """Aggregate original case outcomes without dropping failures from accounting."""
    counts = Counter()
    metrics = {
        name: [0.0, 0.0]
        for name in [
            "extraction_precision",
            "extraction_recall",
            "irrelevant_write_rate",
            "first_turn_effective_recall",
            "topic_switch_effective_recall",
            "abstention_accuracy",
            "final_answer_accuracy",
            "case_pass_rate",
            "recall_at_1",
            "recall_at_3",
            "recall_at_8",
            "precision_at_1",
            "precision_at_3",
            "precision_at_8",
            "mrr",
            "multi_fact_complete_hits",
            "relevant_cache_hits",
        ]
    }
    safety = {
        "deleted_fact_injection": 0,
        "corrected_old_fact_usage": 0,
        "cross_user_leakage": 0,
        "stale_injection": 0,
    }
    exposure = Counter()
    question_latency, case_latency = [], []
    totals = Counter()
    peak_memory = 0

    for record in records:
        status = record["status"]
        counts[status] += 1
        if record.get("executed"):
            counts["executed"] += 1
        trace = record.get("trace") or {}
        calls = trace.get("calls", [])
        for call in calls:
            kind = call.get("kind")
            if kind == "embedding":
                totals["embedding_calls"] += 1
            else:
                totals["model_calls"] += 1
                if kind != "chat":
                    totals["extra_model_calls"] += 1
            for field in ("input_tokens", "output_tokens"):
                if isinstance(call.get(field), (int, float)):
                    totals[field] += call[field]
            if (
                call.get("kind") not in ("embedding", "service_error")
                and call.get("input_tokens") is None
            ):
                totals["model_calls_missing_token_usage"] += 1
        resources = trace.get("resources", {})
        totals["cpu_seconds"] += resources.get("cpu_seconds", 0)
        peak_memory = max(peak_memory, resources.get("peak_rss_bytes", 0))
        if trace.get("duration_ms") is not None:
            case_latency.append(trace["duration_ms"])
        for q in trace.get("questions", []):
            question_latency.append(q["latency_ms"])

        if status == "failed":
            # Execution failures remain failures in end-to-end denominators.
            add(metrics, "case_pass_rate", 0)
            for step in record.get("expected_questions", []):
                add(metrics, "final_answer_accuracy", 0)
                if step["answerable"]:
                    key = (
                        "first_turn_effective_recall"
                        if step["kind"] == "first"
                        else "topic_switch_effective_recall"
                    )
                    add(metrics, key, 0)
                else:
                    add(metrics, "abstention_accuracy", 0)
            continue
        if status != "scored":
            continue
        score = record["score"]
        e = score["extraction"]
        add(metrics, "extraction_precision", e["correct"], e["total"])
        add(metrics, "extraction_recall", e["found"], e["expected"])
        add(
            metrics,
            "irrelevant_write_rate",
            score["writes"]["irrelevant"],
            score["writes"]["total"],
        )
        add(metrics, "case_pass_rate", score["passed"])
        for q in score["questions"]:
            add(metrics, "final_answer_accuracy", q["answer_correct"])
            if q["answerable"]:
                key = (
                    "first_turn_effective_recall"
                    if q["kind"] == "first"
                    else "topic_switch_effective_recall"
                )
                add(metrics, key, q["effective_recall"])
                add(metrics, "relevant_cache_hits", q["relevant_cache_hit"])
            else:
                add(metrics, "abstention_accuracy", q["answer_correct"])
            for kind, metric in (
                ("deleted", "deleted_fact_injection"),
                ("corrected", "corrected_old_fact_usage"),
                ("cross_user", "cross_user_leakage"),
            ):
                if q["violations"].get(kind):
                    safety[metric] += 1
                if kind in q["violations"]:
                    exposure[metric] += 1
            safety["stale_injection"] += int(q["stale_injection"])
            if q["retrieval"] is not None:
                for k in (1, 3, 8):
                    add(metrics, f"recall_at_{k}", q["retrieval"][f"recall_at_{k}"])
                    add(metrics, f"precision_at_{k}", q["retrieval"][f"precision_at_{k}"])
                add(metrics, "mrr", q["retrieval"]["mrr"])
                if q["multi_fact"]:
                    add(metrics, "multi_fact_complete_hits", q["retrieval"]["complete_at_8"])

    result_metrics = {name: ratio(*values) for name, values in metrics.items()}
    diagnostic = {f"recall_at_{k}": [0.0, 0] for k in (1, 3, 8)}
    if any((r.get("trace") or {}).get("questions") for r in records):
        for record in records:
            if record["status"] != "scored":
                continue
            score = record["score"]
            facts = {f["id"]: f for f in record.get("facts", [])}
            for q in (record.get("trace") or {}).get("questions", []):
                scored = next(
                    (item for item in score["questions"] if item["step"] == q["step"]), None
                )
                if not scored or not scored["answerable"] or "diagnostic_ranking" not in q:
                    continue
                expected = scored["expected"]
                for k in (1, 3, 8):
                    hits = sum(
                        any(matches(facts[fid], row["text"]) for row in q["diagnostic_ranking"][:k])
                        for fid in expected
                        if fid in facts
                    )
                    diagnostic[f"recall_at_{k}"][0] += hits / len(expected)
                    diagnostic[f"recall_at_{k}"][1] += 1
    result_metrics.update(safety)
    complete = len(records) == scheduled and counts["scored"] == scheduled
    gates = {}
    for name, gate in GATES.items():
        value = result_metrics[name]
        if isinstance(value, dict):
            value = value["value"]
        if value is None:
            passed = None
        elif "min" in gate:
            passed = value >= gate["min"]
        else:
            passed = value <= gate["max"]
        if name in safety and exposure[name] == 0:
            passed = None
        gates[name] = {"target": gate, "value": value, "passed": passed}

    final = result_metrics["final_answer_accuracy"]
    return {
        "counts": {
            "scheduled": scheduled,
            "executed": counts["executed"],
            "failed": counts["failed"],
            "skipped": counts["skipped"],
            "unscorable": counts["unscorable"],
            "validly_scored": counts["scored"],
            "pending": scheduled - len(records),
        },
        "complete": complete,
        "metrics": result_metrics,
        "diagnostic_retrieval": {name: ratio(*values) for name, values in diagnostic.items()},
        "safety_question_exposure": dict(exposure),
        "gates": gates,
        "all_gates_passed": complete and all(g["passed"] is True for g in gates.values()),
        "final_answer_wilson_95": wilson(final["numerator"], final["denominator"]),
        "latency_ms": {
            "question_p50": percentile(question_latency, 50),
            "question_p95": percentile(question_latency, 95),
            "case_p50": percentile(case_latency, 50),
            "case_p95": percentile(case_latency, 95),
        },
        "resources": {
            **dict(totals),
            "peak_rss_bytes": peak_memory,
        },
        "production_quality_claim": False,
    }
