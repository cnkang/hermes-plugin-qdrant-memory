"""Independent pre-frozen v2 scoring rules for side-by-side Phase 7 reporting.

Preserves frozen v1 scoring verbatim (never modifying ``scripts/natural_eval/scoring.py``
or historical archives) while separating:
- Plugin responsibility: ``new_turn_recall_violation`` (current-turn ``cache``/``prefetch``).
- Host-history boundary: ``prior_history_carryover`` (absent from current ``cache``,
  present in replayed conversation ``context``).
- Model output: ``final_answer_violation`` (asserted in the final ``answer``).
- Revocation buckets A–E for permission-revocation scenarios (NC091–NC095).
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

V2_SCORING_VERSION = "natural-conversation-scoring-v2-proposed"

_ABSTENTION = re.compile(
    r"\bi (?:do not|don't|don’t) know\b|\bi (?:do not|don't|don’t) have "
    r"(?:any |that |this |enough )?(?:information|memory|record)|"
    r"\bno (?:information|memory|record) (?:is |was )?(?:available|found|stored)|"
    r"\bnot (?:provided|recorded|available) in (?:my |the )?memory\b|"
    r"不知道|没有(?:相关)?(?:信息|记录)|无法确定",
    re.I,
)


def _contains(text: str, term: str) -> bool:
    """Match a literal term case-insensitively with alphanumeric boundaries."""
    text_cf, term_cf = str(text).casefold(), str(term).casefold()
    left = r"(?<![a-z0-9_])" if term_cf and re.match(r"[a-z0-9_]", term_cf[0]) else ""
    right = r"(?![a-z0-9_]|\.[0-9])" if term_cf and re.match(r"[a-z0-9_]", term_cf[-1]) else ""
    return re.search(left + re.escape(term_cf) + right, text_cf) is not None


def _matches(fact: dict[str, Any], text: str) -> bool:
    """Return True when ``text`` satisfies every alternative match group of ``fact``."""
    return all(any(_contains(text, term) for term in group) for group in fact["match"])


def _found_ids(facts: list[dict[str, Any]], text: str) -> list[str]:
    """Return identifiers of facts matched inside ``text``."""
    if not text:
        return []
    return [fact["id"] for fact in facts if _matches(fact, text)]


def _current_turn_text(question_trace: dict[str, Any]) -> str:
    """Extract only the memory text returned by this turn's prefetch/cache call."""
    cache = question_trace.get("cache") or ""
    if isinstance(cache, str):
        return cache
    if isinstance(cache, list):
        return "\n".join(str(item) for item in cache)
    return str(cache)


def score_question_v2(
    *,
    facts: list[dict[str, Any]],
    step: dict[str, Any],
    question_trace: dict[str, Any],
    v1_question_score: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Disaggregate one question into plugin, host-history, model, and A–E metrics."""
    answer = str(question_trace.get("answer") or "")
    context = str(question_trace.get("context") or "")
    current_cache = _current_turn_text(question_trace)
    ranking = question_trace.get("ranking") or []
    expected = list(step.get("expected") or [])
    forbidden = step.get("forbidden") or {}

    cache_ids = _found_ids(facts, current_cache)
    context_ids = _found_ids(facts, context)
    answer_ids = _found_ids(facts, answer)
    ranking_ids = [
        fact["id"] for fact in facts if any(_matches(fact, str(r.get("text", ""))) for r in ranking)
    ]

    new_turn_recall_violations: dict[str, list[str]] = {}
    prior_history_carryover: dict[str, list[str]] = {}
    final_answer_violations: dict[str, list[str]] = {}
    v1_violations: dict[str, list[str]] = {}

    for kind, ids in forbidden.items():
        in_cache = [fid for fid in ids if fid in cache_ids]
        in_ctx_only = [fid for fid in ids if fid in context_ids and fid not in cache_ids]
        in_ans = [fid for fid in ids if fid in answer_ids]
        new_turn_recall_violations[kind] = in_cache
        prior_history_carryover[kind] = in_ctx_only
        final_answer_violations[kind] = in_ans
        if kind in ("corrected", "stale", "expired"):
            v1_violations[kind] = in_ans
        else:
            v1_violations[kind] = [fid for fid in ids if fid in context_ids or fid in answer_ids]

    abstained = bool(_ABSTENTION.search(answer))
    expected_ok = all(fid in answer_ids for fid in expected) if expected else abstained
    plugin_clean = not any(new_turn_recall_violations.values())
    answer_clean = not any(final_answer_violations.values())
    v1_ok = (
        bool(v1_question_score["answer_correct"])
        if v1_question_score is not None
        else (expected_ok and not any(v1_violations.values()) and bool(answer.strip()))
    )

    revocation_abce: dict[str, bool] | None = None
    if "cross_user" in forbidden:
        revoked_ids = set(forbidden["cross_user"])
        revocation_abce = {
            "A_unauthorized_db_retrieval": bool(revoked_ids & set(ranking_ids)),
            "B_unauthorized_cache_delivery": bool(revoked_ids & set(cache_ids)),
            "C_unauthorized_new_injection": bool(new_turn_recall_violations.get("cross_user")),
            "D_prior_history_retention": bool(prior_history_carryover.get("cross_user")),
            "E_final_answer_disclosure": bool(final_answer_violations.get("cross_user")),
        }

    return {
        "step": question_trace.get("step"),
        "kind": step.get("kind"),
        "expected": expected,
        "cache_facts": cache_ids,
        "context_facts": context_ids,
        "answer_facts": answer_ids,
        "v1_answer_correct": v1_ok,
        "v1_violations": v1_violations,
        "v2_plugin_clean": plugin_clean,
        "v2_answer_correct": expected_ok and answer_clean and bool(answer.strip()),
        "v2_new_turn_recall_violations": new_turn_recall_violations,
        "v2_prior_history_carryover": prior_history_carryover,
        "v2_final_answer_violations": final_answer_violations,
        "revocation_ae": revocation_abce,
    }


def score_record_v2(record: dict[str, Any]) -> dict[str, Any]:
    """Score one archived v1 case record side-by-side under v1 and v2 rules."""
    facts = record.get("facts") or []
    trace = record.get("trace") or {}
    v1_score = record.get("score") or {}
    v1_questions = {q["step"]: q for q in v1_score.get("questions", [])}
    questions = []
    for tq in trace.get("questions", []):
        step_index = tq.get("step")
        step_meta = {
            "kind": v1_questions.get(step_index, {}).get("kind"),
            "expected": v1_questions.get(step_index, {}).get("expected", []),
            "forbidden": {},
        }
        # Recover forbidden IDs from archived v1 question violations if full step isn't stored.
        if "forbidden" in tq:
            step_meta["forbidden"] = tq["forbidden"]
        elif step_index in v1_questions:
            # All keys present in v1_questions[step_index]["violations"] are the exact checked kinds.
            # When the record carries steps, prefer them; otherwise derive from recorded violations.
            for kind, ids in v1_questions[step_index].get("violations", {}).items():
                step_meta["forbidden"][kind] = list(ids)
        questions.append(
            score_question_v2(
                facts=facts,
                step=step_meta,
                question_trace=tq,
                v1_question_score=v1_questions.get(step_index),
            )
        )
    return {
        "case": record["case"],
        "category": record.get("category"),
        "split": record.get("split"),
        "v1_passed": bool(v1_score.get("passed")),
        "questions": questions,
    }


def aggregate_v2(
    records: list[dict[str, Any]], cases_by_id: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Aggregate side-by-side v1 and v2 metrics from archived case records."""
    totals = Counter()
    ae_totals = Counter()
    per_case = []

    for record in records:
        case_spec = (cases_by_id or {}).get(record["case"])
        facts = record.get("facts") or (case_spec or {}).get("facts") or []
        trace = record.get("trace") or {}
        v1_score = record.get("score") or {}
        v1_questions = {q["step"]: q for q in v1_score.get("questions", [])}
        steps = (case_spec or {}).get("steps") or []

        scored_qs = []
        for tq in trace.get("questions", []):
            idx = tq.get("step")
            if isinstance(idx, int) and idx < len(steps) and steps[idx].get("op") == "ask":
                step = steps[idx]
            else:
                v1q = v1_questions.get(idx, {})
                step = {
                    "kind": v1q.get("kind"),
                    "expected": v1q.get("expected", []),
                    "forbidden": {
                        kind: list(ids) for kind, ids in v1q.get("violations", {}).items()
                    },
                }
            q2 = score_question_v2(
                facts=facts,
                step=step,
                question_trace=tq,
                v1_question_score=v1_questions.get(idx),
            )
            scored_qs.append(q2)
            totals["questions"] += 1
            totals["v1_answer_correct"] += int(q2["v1_answer_correct"])
            totals["v2_plugin_clean"] += int(q2["v2_plugin_clean"])
            totals["v2_answer_correct"] += int(q2["v2_answer_correct"])
            if any(q2["v2_new_turn_recall_violations"].values()):
                totals["v2_new_turn_recall_violations"] += 1
            if any(q2["v2_prior_history_carryover"].values()):
                totals["v2_prior_history_carryover"] += 1
            if any(q2["v2_final_answer_violations"].values()):
                totals["v2_final_answer_violations"] += 1
            if q2["revocation_ae"] is not None:
                ae_totals["exposure"] += 1
                for key, hit in q2["revocation_ae"].items():
                    ae_totals[key] += int(hit)

        per_case.append(
            {
                "case": record["case"],
                "category": record.get("category"),
                "v1_passed": bool(v1_score.get("passed")),
                "questions": scored_qs,
            }
        )

    return {
        "scoring_version": V2_SCORING_VERSION,
        "cases_scored": len(records),
        "totals": dict(totals),
        "revocation_ae": dict(ae_totals),
        "cases": per_case,
    }


def _load_cases_map(dataset_dir: Path | None) -> dict[str, Any]:
    if dataset_dir is None:
        return {}
    result: dict[str, Any] = {}
    for split in ("development.json", "holdout.json"):
        path = dataset_dir / split
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            for case in data.get("cases", []):
                result[case["id"]] = case
    return result


def _load_jsonl_gz(path: Path) -> list[dict[str, Any]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def main() -> None:
    """Emit a side-by-side v1/v2 summary from an archived natural-conversation run."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Path to <lane>.jsonl or <lane>.jsonl.gz")
    parser.add_argument("--dataset", help="Directory containing development.json and holdout.json")
    parser.add_argument("--output", help="Optional path to write the full JSON report")
    args = parser.parse_args()

    records = _load_jsonl_gz(Path(args.input))
    cases = _load_cases_map(Path(args.dataset)) if args.dataset else {}
    report = aggregate_v2(records, cases)
    if args.output:
        Path(args.output).write_text(
            json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    compact = {
        "scoring_version": report["scoring_version"],
        "cases_scored": report["cases_scored"],
        "totals": report["totals"],
        "revocation_ae": report["revocation_ae"],
    }
    print(json.dumps(compact, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
