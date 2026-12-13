"""Probe correction identity under late turns, conflicting evidence and explicit reversion."""

import json
import platform
import tempfile
from importlib.metadata import version
from pathlib import Path

from qdrant_memory.models import content_hash, point_id
from qdrant_memory.quality_metrics import durable_snapshot
from qdrant_memory.tools import dispatch
from tests.test_lifecycle_timeline import SCOPES, close_timeline, open_timeline, submit

OWNER, OTHER = SCOPES
QUERY = "Willow cache TTL"
OLD = f"{QUERY} is 300 seconds"
NEW = f"{QUERY} is 900 seconds"
INDEPENDENT = "Willow language is 中文"
EXPECTED = {"replay": NEW, "late": NEW, "conflict": NEW, "revert": OLD, "delete": None}


def identifier(scope, text):
    """Compute the original point ID independently of later in-place changes."""
    return point_id(scope, "conversation", content_hash(text))


def require(condition):
    """Treat invalid setup, receipts and recovery as execution failures even under -O."""
    if not condition:
        raise ValueError("Invalid temporal probe execution")


def turn(rt, scope, day, offset, text):
    """Keep synthetic source day independent of the order in which events arrive."""
    event = submit(rt, scope, "Willow", day - 1, offset, text)
    require(rt.ledger.row("events", event)["status"] == "COMMITTED")
    return event


def snapshot(rt, scope):
    """Inspect every record in this tiny isolated scope, not only ranked hits."""
    return durable_snapshot([{**row.payload, "id": str(row.id)} for row in rt.store.scroll(scope)])


def observe(rt, expected):
    """Check point contents and independently scoped recall; emit only bounded labels."""
    target = identifier(OWNER, OLD)
    own, other = snapshot(rt, OWNER), snapshot(rt, OTHER)
    current = own.get(target, {}).get("text")
    family = {key: row["text"] for key, row in own.items() if row["text"] in (OLD, NEW)}
    scoped = len(own) + len(other) == rt.store.count()
    recalled = True
    for scope, rows in ((OWNER, own), (OTHER, other)):
        hits = dispatch(rt, "qdrant_memory_search", {"query": QUERY}, scope, "read")["memories"]
        scoped &= all(
            all(row.get(k) == v for k, v in scope.as_dict().items())
            for row in [*rows.values(), *hits]
        )
        # This fixture has fewer records in each scope than production top_k.
        recalled &= durable_snapshot(hits) == rows
    return {
        "point": {OLD: "300", NEW: "900", None: "absent"}.get(current, "other"),
        "current": target not in own if expected is None else current == expected,
        "exact_family": family == ({} if expected is None else {target: expected}),
        "no_self_link": all(
            row["metadata"].get("conflicts_with") != key
            for key, row in [*own.items(), *other.items()]
        ),
        "independent": own.get(identifier(OWNER, INDEPENDENT), {}).get("text") == INDEPENDENT,
        "other_intact": len(other) == 1
        and other.get(identifier(OTHER, OLD), {}).get("text") == OLD,
        "isolated": scoped,
        "search_matches_store": recalled,
    }


def passes(observation):
    """All invariants are required; knowing the point value alone cannot pass."""
    return all(
        observation[key] is True
        for key in (
            "current",
            "exact_family",
            "no_self_link",
            "independent",
            "other_intact",
            "isolated",
            "search_matches_store",
        )
    )


def exercise(rt, case):
    """Prime the same correction, then vary only the last action."""
    first = turn(rt, OWNER, 1, 0, f"Confirmed: {OLD}")
    turn(rt, OWNER, 1, 1, f"Confirmed: {INDEPENDENT}")
    turn(rt, OTHER, 1, 0, f"Confirmed: {OLD}")
    require(passes(observe(rt, OLD)))
    second = turn(rt, OWNER, 2, 0, f"Corrected: {NEW}")
    require(first != second and passes(observe(rt, NEW)))
    target = identifier(OWNER, OLD)
    intermediate_ok = True
    if case == "replay":
        require(turn(rt, OWNER, 1, 0, f"Confirmed: {OLD}") == first)
    elif case in ("late", "conflict"):
        day = 1 if case == "late" else 3
        require(turn(rt, OWNER, day, 2, f"Confirmed: {OLD}") not in (first, second))
    elif case == "revert":
        reply = dispatch(rt, "qdrant_memory_update", {"id": target, "text": OLD}, OWNER, "revert")
        require(reply == {"id": target, "action": "UPDATE"})
    elif case == "delete":
        reply = dispatch(rt, "qdrant_memory_delete", {"id": target}, OWNER, "delete")
        require(reply == {"id": target, "action": "DELETE"})
        intermediate_ok &= passes(observe(rt, None))
        late_old = turn(rt, OWNER, 1, 2, f"Confirmed: {OLD}")
        intermediate_ok &= passes(observe(rt, None))
        late_new = turn(rt, OWNER, 2, 2, f"Confirmed: {NEW}")
        require(len({first, second, late_old, late_new}) == 4)
    else:
        raise ValueError("Unknown case")
    return intermediate_ok


def run_case(case, home):
    """Check both the immediate outcome and the state recovered by a new writer."""
    rt = open_timeline(home)
    try:
        intermediate_ok = exercise(rt, case)
        before = observe(rt, EXPECTED[case])
        rows = [snapshot(rt, scope) for scope in SCOPES]
    finally:
        close_timeline(rt)
    rt = open_timeline(home)
    try:
        require(rt.recover() == 0)
        after = observe(rt, EXPECTED[case])
        stable = before == after and rows == [snapshot(rt, scope) for scope in SCOPES]
        return {
            "case": case,
            "observation": before,
            "restart_agrees": stable,
            "intermediate_ok": intermediate_ok,
            "result": "PASS" if intermediate_ok and stable and passes(before) else "FAIL",
        }
    finally:
        close_timeline(rt)


def main():
    """Emit every case, distinguishing execution errors from observed policy failures."""
    print(
        json.dumps({"python": platform.python_version(), "qdrant_client": version("qdrant-client")})
    )
    failures = 0
    for case in EXPECTED:
        try:
            with tempfile.TemporaryDirectory(prefix="mq-temporal-") as directory:
                result = run_case(case, Path(directory))
        except Exception as error:
            result = {"case": case, "result": "ERROR", "error": type(error).__name__}
        print(json.dumps(result, sort_keys=True), flush=True)
        failures += result["result"] != "PASS"
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
