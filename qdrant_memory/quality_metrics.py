"""Fail-closed scoring for anonymous lifecycle evaluations; no memory I/O."""

import re
import unicodedata

from .percentiles import nearest_rank

THRESHOLDS = {"precision": 0.95, "positive_case_recall": 0.9, "recall_at_5": 0.9, "mrr": 0.8}


def matches(text, fact):
    """Match all annotated concept groups without counting Latin word substrings."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return all(
        any(
            re.search(
                r"(?<![a-z0-9_])"
                + re.escape(unicodedata.normalize("NFKC", term).casefold())
                + r"(?![a-z0-9_])",
                text,
            )
            for term in alternatives
        )
        for alternatives in fact["terms"]
    )


def _validate_case(case, identifiers, facts):
    """Validate one case identity and collect the facts it expects."""
    key = case.get("id")
    expected = case.get("expected")
    if not isinstance(key, str) or not key or key in identifiers or not isinstance(expected, list):
        raise ValueError("Unique case IDs and explicit expected facts are required")
    identifiers.add(key)
    for fact in expected:
        _validate_fact(fact, facts)


def _validate_fact(fact, facts):
    """Validate one annotated fact and its concept/synonym groups."""
    key, terms = fact.get("id"), fact.get("terms")
    if not isinstance(key, str) or not key or key in facts:
        raise ValueError("Unique fact IDs are required")
    if (
        not isinstance(terms, list)
        or not terms
        or any(
            not isinstance(group, list)
            or not group
            or any(not isinstance(term, str) or not term.strip() for term in group)
            for group in terms
        )
    ):
        raise ValueError("Each fact requires nonempty concept/synonym groups")
    facts[key] = fact


def _validate_query(query, identifiers, facts):
    """Validate one retrieval query against the known fact set."""
    key = query.get("id")
    if (
        not isinstance(key, str)
        or not key
        or key in identifiers
        or query.get("expected") not in facts
    ):
        raise ValueError("Unique query IDs and known expected facts are required")
    identifiers.add(key)


def validate_gold(dataset):
    """Reject ambiguous IDs, missing positive examples and malformed annotations."""
    cases, queries = dataset.get("cases"), dataset.get("queries")
    if not isinstance(cases, list) or not cases or not isinstance(queries, list) or not queries:
        raise ValueError("Nonempty cases and retrieval queries are required")
    identifiers, facts = set(), {}
    for case in cases:
        _validate_case(case, identifiers, facts)
    identifiers = set()
    for query in queries:
        _validate_query(query, identifiers, facts)
    return facts


def _matched_count(rows, facts):
    """Use maximum matching so duplicate rows and overlapping labels cannot inflate TP."""
    assigned = {}

    def assign(row, seen):
        for index, fact in enumerate(facts):
            if index in seen or not matches(rows[row], fact):
                continue
            seen.add(index)
            if index not in assigned or assign(assigned[index], seen):
                assigned[index] = row
                return True
        return False

    return sum(assign(row, set()) for row in range(len(rows)))


def _extraction_totals(cases, extractions):
    """Count matched, unmatched and negative extraction outcomes per case."""
    totals = {"true": 0, "false": 0, "positives": 0, "recalled": 0, "negatives": 0}
    complete = True
    for case in cases:
        rows = extractions.get(case["id"], [])
        if not isinstance(rows, list) or any(not isinstance(row, str) for row in rows):
            rows, complete = [], False
        expected = case["expected"]
        matched = _matched_count(rows, expected)
        totals["true"] += matched
        totals["false"] += len(rows) - matched
        totals["negatives"] += not expected and not rows
        if expected:
            totals["positives"] += 1
            totals["recalled"] += matched == len(expected)
    return totals, complete


def _reciprocal_ranks(queries, retrievals):
    """Rank the expected fact inside the top five rows of every retrieval."""
    ranks, complete = [], True
    for query in queries:
        rows = retrievals.get(query["id"], [])
        if not isinstance(rows, list) or any(
            row is not None and not isinstance(row, str) for row in rows
        ):
            rows, complete = [], False
        top = rows[:5]
        ranks.append(1 / (top.index(query["expected"]) + 1) if query["expected"] in top else 0)
    return ranks, complete


def _run_summary(totals, ranks, complete):
    """Build the metric envelope from the counted extraction and retrieval steps."""
    true, false = totals["true"], totals["false"]
    return {
        "precision": true / (true + false) if true + false else 0,
        "positive_case_recall": totals["recalled"] / totals["positives"],
        "recall_at_5": sum(rank > 0 for rank in ranks) / len(ranks),
        "mrr": sum(ranks) / len(ranks),
        "rank_limit": 5,
        "true_positives": true,
        "false_positives": false,
        "negative_cases_rejected": totals["negatives"],
        "complete": complete,
        "thresholds": THRESHOLDS.copy(),
    }


def _integrity_holds(evidence):
    """Require zero leakage/failures and confirmed replay and restart evidence."""
    counters = all(
        type(evidence.get(key)) is int and evidence[key] == 0
        for key in ("scope_leaks", "provider_failures")
    )
    flags = all(evidence.get(key) is True for key in ("replay_safe", "restart_safe"))
    return counters and flags


def score_run(dataset, evidence):
    """Require complete extraction/retrieval, zero leakage and confirmed replay/restart."""
    validate_gold(dataset)
    extractions = evidence.get("extractions", {})
    retrievals = evidence.get("retrievals", {})
    if not isinstance(extractions, dict):
        extractions = {}
    if not isinstance(retrievals, dict):
        retrievals = {}
    totals, extractions_ok = _extraction_totals(dataset["cases"], extractions)
    ranks, retrievals_ok = _reciprocal_ranks(dataset["queries"], retrievals)
    complete = set(extractions) == {case["id"] for case in dataset["cases"]}
    complete &= set(retrievals) == {query["id"] for query in dataset["queries"]}
    complete = complete and extractions_ok and retrievals_ok
    result = _run_summary(totals, ranks, complete)
    passing = (
        complete
        and _integrity_holds(evidence)
        and all(result[key] >= value for key, value in THRESHOLDS.items())
    )
    result["status"] = "PASS" if passing else "FAIL"
    return result


def _context_complete(expected, rows):
    """Require exactly one observation per expected case identity."""
    identities = [row.get("case_id") for row in rows if isinstance(row, dict)]
    complete = bool(expected) and len(identities) == len(rows) == len(expected)
    return complete and set(identities) == expected


def _context_totals(rows, facts, space_id, visibility):
    """Count injected memories, incorrect memories and scope violations."""
    injected = incorrect = scope_violations = 0
    complete = True
    for observation in rows:
        memories = observation.get("memories") if isinstance(observation, dict) else None
        if not isinstance(memories, list):
            complete = False
            continue
        for memory in memories:
            injected += 1
            if not isinstance(memory, dict):
                incorrect += 1
                continue
            scope_ok = memory.get("space_id") == space_id and memory.get("visibility") == visibility
            scope_violations += not scope_ok
            known = isinstance(memory.get("text"), str) and any(
                matches(memory["text"], fact) for fact in facts
            )
            incorrect += not (scope_ok and known)
    return injected, incorrect, scope_violations, complete


def score_contexts(data, observations, *, space_id, visibility):
    """Score actual Pi input against project facts using the project-only READER grant.

    Private-write Pi turns also read project memory in this fixed evaluation;
    this scorer does not claim to validate private-memory context injection.
    """
    validate_gold(data)
    expected = {row["id"] for row in data["cases"] if row.get("route") in {"pi", "project"}}
    facts = [
        fact for row in data["cases"] if row.get("route") == "project" for fact in row["expected"]
    ]
    rows = observations if isinstance(observations, list) else []
    injected, incorrect, scope_violations, observed_ok = _context_totals(
        rows, facts, space_id, visibility
    )
    complete = _context_complete(expected, rows) and observed_ok
    return {
        "status": "PASS" if complete and injected > 0 and incorrect == 0 else "FAIL",
        "complete": complete,
        "observed_turns": len(rows),
        "injected_memories": injected,
        "incorrect_memories": incorrect,
        "scope_violations": scope_violations,
        "incorrect_memory_injection_rate": incorrect / injected if injected else None,
    }


def latency_summary(values):
    """Report nearest-rank p95; an unmeasured series never becomes zero latency."""
    if not values:
        return {"samples": 0, "p50_ms": None, "p95_ms": None}
    ordered = sorted(values)
    return {
        "samples": len(values),
        "p50_ms": nearest_rank(ordered, 50),
        "p95_ms": nearest_rank(ordered, 95),
    }


def durable_snapshot(hits):
    """Compare every returned payload field; similarity scores are computed, not stored."""
    result = {}
    for hit in hits:
        identity = hit["id"]
        if identity in result:
            raise ValueError("Duplicate identity in restart evidence")
        result[identity] = {key: value for key, value in hit.items() if key != "score"}
    return result


MUTATION_CHECKS = (
    "same_agent_continuation",
    "supersession",
    "multilingual",
    "cross_agent_handoff",
    "readonly_denied",
    "delete_replay",
    "deleted_absent",
    "revocation_denied",
    "cas_one_winner",
    "restart_durable",
    "restart_no_model_calls",
)


def score_mutations(checks, *, obsolete_hits, observed_hits, writer_agent=None, reader_agent=None):
    """Require all mutation/isolation scenarios and observed absence of obsolete recall."""
    complete = set(checks) == set(MUTATION_CHECKS)
    valid_counts = (
        type(obsolete_hits) is int
        and type(observed_hits) is int
        and 0 <= obsolete_hits <= observed_hits
        and observed_hits > 0
    )
    passing = complete and all(value is True for value in checks.values())
    distinct_agents = (
        isinstance(writer_agent, str)
        and bool(writer_agent.strip())
        and isinstance(reader_agent, str)
        and bool(reader_agent.strip())
        and writer_agent != reader_agent
    )
    passing = passing and valid_counts and obsolete_hits == 0 and distinct_agents
    return {
        "status": "PASS" if passing else "FAIL",
        "complete": complete,
        "checks": checks,
        "handoff_agents": {"writer": writer_agent, "reader": reader_agent},
        "obsolete_hits": obsolete_hits,
        "observed_hits": observed_hits,
        "obsolete_hit_rate": obsolete_hits / observed_hits if valid_counts else None,
    }
