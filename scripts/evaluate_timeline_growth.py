"""Run the MQ longitudinal pilot in disposable storage and emit JSON Lines."""

import hashlib
import json
import platform
import tempfile
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from qdrant_memory.models import content_hash, point_id
from qdrant_memory.percentiles import nearest_rank
from qdrant_memory.tools import dispatch
from tests.test_lifecycle_timeline import SCOPES, close_timeline, open_timeline, submit

ROOT = Path(__file__).resolve().parents[1]
# Bind the actual ordered inputs, independently of checkout line endings.
TEXTS_SHA256 = "42c9113b67119e5a747ab5c8e8ab82f0ca5a2f071b4abcaba2aafd3361bf5229"
QUERY = "Willow cache TTL"
OLD = f"{QUERY} is 300 seconds"
NEW = f"{QUERY} is 900 seconds"


def require(condition, message):
    """Keep contract checks active even with Python optimization."""
    if not condition:
        raise ValueError(message)


def emit(**fields):
    """Flush each completed checkpoint before advancing."""
    print(json.dumps(fields, sort_keys=True), flush=True)


def tree_bytes(root):
    """Sum logical file lengths including live SQLite sidecars."""
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


def explicit_id(index, text):
    """Bind a manual write to its expected synthetic user and normalized text."""
    return point_id(SCOPES[index % 2], "manual_tool", content_hash(text))


def check(rt, memories, size, identifier, expected):
    """Verify complete ranked text, scoped identity and both users' counts."""
    owner, other = SCOPES
    hits = rt.store.search(QUERY, owner)
    foreign = rt.store.search(QUERY, other)
    wanted = [] if expected is None else [(identifier, expected)]
    for scope, results in ((owner, hits), (other, foreign)):
        for hit in results:
            require(all(hit.payload.get(k) == v for k, v in scope.as_dict().items()), "scope")

    def sentinels(results):
        return [
            (str(hit.id), hit.payload["text"])
            for hit in results
            if str(hit.id) == identifier or hit.payload["text"] in (OLD, NEW)
        ]

    require(sentinels(hits) == wanted, "stale or missing sentinel")
    if expected is not None:
        require(str(hits[0].id) == identifier, "ranking")
    require(not sentinels(foreign) and rt.store.get(identifier, other) is None, "scope isolation")
    # Counts and a ranked prefix cannot detect a swap between users. Only
    # inspect the full collection in this isolated, synthetic pilot.
    corpus = Counter(
        (SCOPES[i % 2].user_id, SCOPES[i % 2].agent_id, row["text"], explicit_id(i, row["text"]))
        for i, row in enumerate(memories[:size])
    )
    if expected is not None:
        corpus[(owner.user_id, owner.agent_id, expected, identifier)] += 1
    actual = Counter(
        (row.payload["user_id"], row.payload["agent_id"], row.payload["text"], str(row.id))
        for row in rt.store.scroll()
    )
    require(actual == corpus, "scoped corpus")
    require(rt.store.count(owner) == size // 2 + len(wanted), "owner count")
    require(rt.store.count(other) == size // 2, "other count")
    if expected is None:
        require(rt.store.get(identifier, owner) is None, "deleted point")


def fill(rt, memories, start, end):
    """Time ordinary explicit admission through Runtime, including its ledger."""
    samples = []
    for index in range(start, end):
        before = time.perf_counter()
        result = rt.add(memories[index]["text"], SCOPES[index % 2])
        samples.append((time.perf_counter() - before) * 1000)
        require(result["action"] == "ADD", "missing distinct admission")
        require(result["id"] == explicit_id(index, memories[index]["text"]), "add identity")
    duplicate = rt.add(memories[start]["text"], SCOPES[start % 2])
    require(duplicate["action"] == "SKIP", "duplicate admission")
    require(duplicate["id"] == explicit_id(start, memories[start]["text"]), "duplicate identity")
    samples.sort()
    return {f"write_p{p}_ms": round(nearest_rank(samples, p), 3) for p in (50, 95)}


def run(home, memories):
    """Reopen the same two durable stores for each independent session."""
    identifier = original_event = None
    for phase, (start, end) in enumerate(((0, 100), (100, 360), (360, 360))):
        before = time.perf_counter()
        rt = open_timeline(home)
        try:
            require(rt.recover() == 0, "recovery failures")
            reload_ms = round((time.perf_counter() - before) * 1000, 3)
            if identifier is not None:
                check(rt, memories, start, identifier, OLD if phase == 1 else NEW)
            metrics = {}
            if phase < 2:
                metrics = fill(rt, memories, start, end)
                statement = f"Confirmed: {OLD}" if phase == 0 else f"Corrected: {NEW}"
                event = submit(rt, SCOPES[0], "Willow", phase, 0, statement)
                require(rt.ledger.row("events", event)["status"] == "COMMITTED", "event status")
                if phase == 0:
                    original_event = event
                    hits = rt.store.search(QUERY, SCOPES[0])
                    require(hits and hits[0].payload["text"] == OLD, "initial sentinel")
                    identifier = str(hits[0].id)
            else:
                deleted = dispatch(
                    rt, "qdrant_memory_delete", {"id": identifier}, SCOPES[0], "delete"
                )
                require(
                    deleted["action"] == "DELETE" and deleted["id"] == identifier, "delete identity"
                )
                replay = submit(rt, SCOPES[0], "Willow", 0, 0, f"Confirmed: {OLD}")
                require(replay == original_event, "replay identity")
                require(rt.ledger.row("events", replay)["status"] == "COMMITTED", "replay status")
            check(rt, memories, end, identifier, (OLD, NEW, None)[phase])
            emit(
                session=phase + 1,
                distractors=end,
                writes=end - start,
                open_and_recover_ms=reload_ms,
                ledger_bytes=tree_bytes(home / "qdrant-memory"),
                qdrant_bytes=tree_bytes(home / "qdrant"),
                **metrics,
            )
        finally:
            close_timeline(rt)


def main():
    """Use the versioned MQ scale fixture and declare success only at the end."""
    fixture = (ROOT / "tests/fixtures/retrieval-scale-v1.json").read_bytes()
    memories = json.loads(fixture)["memories"]
    require(len(memories) == 360, "fixture size")
    texts = json.dumps([row["text"] for row in memories], separators=(",", ":")).encode()
    require(hashlib.sha256(texts).hexdigest() == TEXTS_SHA256, "fixture order or content")
    emit(
        fixture_sha256=hashlib.sha256(fixture).hexdigest(),
        ordered_texts_sha256=TEXTS_SHA256,
        python=platform.python_version(),
        platform=platform.platform(),
        qdrant_client=version("qdrant-client"),
    )
    with tempfile.TemporaryDirectory(prefix="mq-timeline-growth-") as directory:
        run(Path(directory), memories)
    emit(result="PASS")


if __name__ == "__main__":
    main()
