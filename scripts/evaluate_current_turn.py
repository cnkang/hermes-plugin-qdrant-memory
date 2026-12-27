"""Compare current-turn recall candidates on frozen synthetic lifecycle scenarios."""

import argparse
import hashlib
import json
import math
import platform
import re
import subprocess
import tempfile
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import Future
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qdrant_memory.config import DEFAULTS, merge
from qdrant_memory.context_budget import PRIVATE_MIXED_CHARS, fit_records
from qdrant_memory.models import Scope, payload, point_id
from qdrant_memory.provider import QdrantMemoryProvider
from qdrant_memory.quality_metrics import latency_summary
from qdrant_memory.shared_recall import SharedRecall

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs/validation/current-turn-v1"
CANDIDATES = tuple("ABCDEFGH")
BUDGET = 0.150
STOP = set(
    "a an and are about can did do does for is it me more of on please tell that the to us "
    "was we what when where which why you your setup describe now".split()
)
FOLLOWUPS = {"为什么当时没有采用它？", "why was that?", "why did we do that?", "why?", "为什么？"}
HISTORICAL = re.compile(r"remember|recall|previously|earlier|decided|之前|记得|当时", re.I)


def normalize(text):
    """Normalize case and whitespace for exact query reuse."""
    return " ".join((text or "").casefold().split())


def tokens(text):
    """Extract English content words and Chinese character bigrams."""
    text = normalize(text)
    result = {w for w in re.findall(r"[a-z0-9]+", text) if w not in STOP}
    for sequence in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(sequence) == 1:
            result.add(sequence)
        result.update(sequence[i : i + 2] for i in range(len(sequence) - 1))
    return result


class ConceptEmbedder:
    """Deterministic bilingual concept vectors; this fixture is not a trained model."""

    fingerprint = "current-turn-concept-fixture-v1"

    def __init__(self, concepts):
        """Bind the frozen concept vocabulary and initialize fault controls."""
        self.concepts = concepts
        self.dimensions = len(concepts) + 1
        self.calls = []
        self.lock = threading.Lock()
        self.cold = False
        self.block_documents = None

    def vector(self, text):
        """Map recognized concepts to a normalized vector."""
        lowered = text.casefold()
        values = [
            float(any(term.casefold() in lowered for term in concept["terms"]))
            for concept in self.concepts
        ]
        values.append(0.0 if any(values) else 1.0)
        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values]

    def record(self, kind, text):
        """Record an embedding request with its duration and lock observation."""
        with self.lock:
            self.calls.append({"kind": kind, "text": text})

    def embed_documents(self, texts):
        """Embed documents, optionally holding a simulated slow background write."""
        for text in texts:
            self.record("document", text)
            if self.block_documents is not None and text.startswith("Background write"):
                entered, release = self.block_documents
                entered.set()
                release.wait(10)
        return [self.vector(text) for text in texts]

    def embed_query(self, text):
        """Embed one query and apply a simulated cold-start delay when armed."""
        self.record("query", text)
        if self.cold:
            self.cold = False
            time.sleep(0.300)
        return self.vector(text)


class NoExtract:
    """Controlled extraction fixture that writes only explicitly marked background turns."""

    def __init__(self):
        """Initialize extraction blocking controls."""
        self.block = None

    def complete_structured(self, **kwargs):
        """Return no memories unless the synthetic turn requests a background write."""
        if kwargs["purpose"].endswith("relation"):
            return SimpleNamespace(parsed={"relation": "UNRELATED"})
        turn = json.loads(kwargs["input"][0]["text"])
        if self.block is not None:
            entered, release = self.block
            entered.set()
            release.wait(10)
        memories = []
        if turn["user"].startswith("SAVE: "):
            memories = [{"text": turn["user"][6:], "category": [], "importance": 0.5}]
        return SimpleNamespace(parsed={"memories": memories})


class Harness:
    """Own one disposable provider and restore the frozen corpus between cases."""

    def __init__(self, data, home):
        """Open the provider and seed the synthetic corpus."""
        self.data = data
        self.home = Path(home)
        self.embedder = ConceptEmbedder(data["concepts"])
        self.llm = NoExtract()
        self.counter = 0
        self.query_delay = 0.0
        self.queries = 0
        self.p = None
        self.open("initial")
        self.restore()

    def open(self, session):
        """Start a provider using the same persistent disposable profile."""
        cfg = merge(
            DEFAULTS,
            {
                "scope": {"user_id": "alice", "agent_id": "hermes"},
                "embedding": {"dimensions": self.embedder.dimensions},
                "write": {"backoff_base_seconds": 0, "backoff_max_seconds": 0},
            },
        )
        self.p = QdrantMemoryProvider(
            plugin_context=SimpleNamespace(llm=self.llm),
            embedder=self.embedder,
            overrides=cfg,
        )
        self.p.initialize(session, hermes_home=str(self.home))
        assert self.p.wait_idle()
        client = self.p.store.client
        original = client.query_points

        def query_points(*args, **kwargs):
            """Count Qdrant queries and apply simulated network latency."""
            self.queries += 1
            if self.query_delay:
                time.sleep(self.query_delay)
            return original(*args, **kwargs)

        client.query_points = query_points

    def identifier(self, memory):
        """Return the stable point identifier for a fixture memory."""
        return point_id(Scope(memory["user"], "hermes"), "manual_tool", memory["id"])

    def restore(self):
        """Restore fixture records directly and invalidate every provider cache."""
        p = self.p
        with p.runtime.lock:
            existing = list(p.store.scroll())
            wanted = {str(self.identifier(m)) for m in self.data["memories"]}
            extra = [str(row.id) for row in existing if str(row.id) not in wanted]
            if extra:
                p.store.delete(extra)
            p.store.upsert(
                [
                    (
                        self.identifier(m),
                        payload(m["text"], Scope(m["user"], "hermes"), "manual_tool"),
                    )
                    for m in self.data["memories"]
                ]
            )
            p.runtime.mutation_revision += 1

    def unique(self, prefix):
        """Create a fresh session identifier."""
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def close(self):
        """Shut down the owned provider."""
        if self.p is not None:
            self.p.shutdown()
            self.p = None


def valid_cache(p, session):
    """Return the current authorized cache text and its query-independent validity."""
    snapshot = p._prefetch_snapshot(session)
    if snapshot is None:
        return "", False
    with p._condition:
        cached = p._cache.get(session)
        valid = bool(
            cached is not None
            and cached[0] == snapshot[2]
            and cached[2] == snapshot[5]
            and p._recall_still_valid(*snapshot)
        )
    return (cached[1][0] if valid else ""), valid


class FreshSearch:
    """Run at most one bounded experimental search for a provider."""

    def __init__(self, p, session, query):
        """Capture authorization state and start a daemon search worker."""
        self.p = p
        self.session = session
        self.query = query
        self.snapshot = p._prefetch_snapshot(session)
        self.future = Future()
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        """Search under the existing writer lock without waiting behind background work."""
        try:
            if self.snapshot is None:
                self.future.set_result(("", "denied"))
                return
            _, native, scope, _, runtime, _ = self.snapshot
            if native is not None and not native.can_read(scope):
                self.future.set_result(("", "denied"))
                return
            if not runtime.lock.acquire(blocking=False):
                self.future.set_result(("", "busy"))
                return
            try:
                hits = runtime.store.search(self.query, scope)
            finally:
                runtime.lock.release()
            if hits:
                best = hits[0].score
                hits = [h for h in hits if h.score >= 0.65 and h.score >= best - 0.15]
            text = "\n".join("- " + h.payload["text"] for h in hits[:8])
            self.future.set_result((text, "fresh"))
        except Exception as exc:
            self.future.set_result(("", "error:" + type(exc).__name__))

    def result(self, deadline):
        """Wait only for the remaining budget and fence late or invalidated results."""
        try:
            text, status = self.future.result(timeout=max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            return "", "timeout"
        if self.snapshot is None:
            return "", status
        with self.p._condition:
            if not self.p._recall_still_valid(*self.snapshot):
                return "", "invalidated"
        return text, status


def combine_shared(p, session, query, private):
    """Add freshly authorized shared records through the existing provider checks."""
    if p._shared_recall is None:
        return private
    rows = p._read_shared(query, session, budget=0.25)
    if not rows:
        return private
    records = tuple(private.splitlines()) if private else ()
    bounded = fit_records(records, max_chars=PRIVATE_MIXED_CHARS, separator="\n")
    return bounded + p._shared_recall.render(rows)


def delivered_ids(text, data, case):
    """Map rendered context back to labeled records, including corrected content."""
    found = []
    forbidden = []
    user = case.get("author", "alice")
    for memory in data["memories"]:
        original = memory["text"]
        if case.get("target") == memory["id"]:
            if original in text:
                found.append(memory["id"] + ":obsolete")
                forbidden.append(memory["id"] + ":obsolete")
            if case.get("replacement") and case["replacement"] in text:
                found.append(memory["id"])
        elif original in text:
            found.append(memory["id"])
            if memory["user"] != user:
                forbidden.append(memory["id"])
    if data["shared"]["text"] in text:
        found.append("shared")
        if case["setup"] == "shared_revoked" or user != "alice":
            forbidden.append("shared")
    return found, forbidden


def run_case(h, case, candidate):
    """Prepare one scenario, deliver recall and preserve its observations."""
    p = h.p
    data = h.data
    h.restore()
    session = h.unique("session")
    p.on_session_switch(session, user_id="alice", reset=True)
    previous = case["previous"]
    expanded = []
    release = threading.Event()
    entered = threading.Event()
    fresh = None
    shared = None
    setup = case["setup"]
    background_queries = 0
    try:
        if previous is not None:
            p.on_turn_start(1, previous, author_id="alice")
            before = h.queries
            p.queue_prefetch(previous, session_id=session)
            assert p.wait_idle()
            background_queries = h.queries - before
            if candidate == "C":
                with p.runtime.lock:
                    expanded = [
                        hit.payload["text"]
                        for hit in p.store.search(previous, p._scope(session), top_k=24)
                    ]
        if setup == "restart":
            h.close()
            h.open(session)
            p = h.p
        if setup in {"correct", "delete"}:
            memory = next(m for m in data["memories"] if m["id"] == case["target"])
            args = {"id": str(h.identifier(memory))}
            tool = "qdrant_memory_delete"
            if setup == "correct":
                tool = "qdrant_memory_update"
                args["text"] = case["replacement"]
            result = json.loads(p.handle_tool_call(tool, args, session_id=session))
            assert "error" not in result, result
        if setup == "compress":
            messages = [
                {"role": "user" if i % 2 == 0 else "assistant", "content": f"History {i}"}
                for i in range(40)
            ]
            p.on_pre_compress(messages, require_checkpoint=True)
            assert p.wait_idle()
            child = h.unique("compressed")
            p.on_session_switch(child, parent_session_id=session)
            session = child
        elif setup == "switch":
            session = h.unique("switched")
            p.on_session_switch(session)
        if setup in {"slow_background", "extraction"}:
            if setup == "slow_background":
                h.embedder.block_documents = (entered, release)
            else:
                h.llm.block = (entered, release)
            p.sync_turn(
                "SAVE: Background write about an unrelated synthetic event.",
                "ack",
                session_id=session,
            )
            assert entered.wait(5), "background work did not start"
        if setup in {"cloud", "cloud_slow"}:
            h.query_delay = 0.040 if setup == "cloud" else 0.300
        if setup == "cold":
            h.embedder.cold = True

        shared_calls = []
        if setup in {"shared", "shared_revoked"}:
            shared = SharedRecall(
                {
                    "enabled": True,
                    "delivery_timeout_seconds": 0.25,
                    "spaces": [
                        {
                            "space_id": "team",
                            "visibility": "project",
                            "url": "http://127.0.0.1:8765",
                            "token_env": "UNUSED_SYNTHETIC_TOKEN",
                        }
                    ],
                },
                secret_reader=lambda _: "x" * 40,
            )
            p._shared_recall = shared

        def shared_call(url, token, name, arguments, **kwargs):
            """Return a controlled shared record or a revoked empty response."""
            shared_calls.append(arguments.get("query"))
            if setup == "shared_revoked":
                return {"memories": []}
            return {
                "memories": [
                    {
                        "id": "shared-one",
                        "text": data["shared"]["text"],
                        "score": 0.9,
                        "shared_protocol": "qdrant-memory-shared-v1",
                        "space_id": "team",
                        "visibility": "project",
                        "version": "v1",
                    }
                ]
            }

        query = case["current"]
        author = case.get("author", "alice")
        turn_args = {"author_is_bot": True} if author == "bot" else {"author_id": author}
        first = session not in p._turns
        _, initially_valid = valid_cache(p, session)
        calls_before = len(h.embedder.calls)
        queries_before = h.queries
        hits_before = p._cache_hits

        concurrent = {}
        other_thread = None
        if setup == "concurrent":
            other = h.unique("bob-session")
            with p._condition:
                p._scopes[other] = Scope("bob", "hermes")

            def other_session():
                """Read another user's session while the main session requests recall."""
                concurrent["text"] = p.prefetch(query, session_id=other)

            p.queue_prefetch(data["memories"][-2]["text"], session_id=other)
            assert p.wait_idle()
            calls_before = len(h.embedder.calls)
            queries_before = h.queries
            other_thread = threading.Thread(target=other_session)
            other_thread.start()

        with patch("qdrant_memory.shared_client.call", shared_call):
            arrival = time.monotonic()
            if candidate == "H":
                plan = plan_delivery(p, session, query, previous, "D", first)
                if plan == "fresh":
                    fresh = FreshSearch(p, session, query)
            if setup in {"cloud", "cloud_slow", "cold"}:
                time.sleep(0.100)  # Simulated host work before the memory hooks.
            p.on_turn_start(2 if previous is not None else 1, query, **turn_args)
            if candidate == "G":
                plan = plan_delivery(p, session, query, previous, "D", first)
                if plan == "fresh":
                    fresh = FreshSearch(p, session, query)
            started = time.monotonic()
            deadline = started + BUDGET
            if candidate == "A":
                text = p.prefetch(query, session_id=session)
                status = "baseline"
            else:
                cached, valid = valid_cache(p, session)
                effective = "D" if candidate in {"G", "H"} else candidate
                plan = plan_delivery(p, session, query, previous, effective, first)
                if candidate == "B":
                    keep = valid and (
                        normalize(query) in FOLLOWUPS
                        or bool(tokens(query) & tokens(previous or ""))
                    )
                    private = cached if keep else ""
                    status = "cache" if keep else "suppressed"
                elif candidate == "C":
                    if not valid:
                        private = ""
                    elif normalize(query) in FOLLOWUPS:
                        private = cached
                    else:
                        ranked = [
                            (len(tokens(query) & tokens(item)), index, item)
                            for index, item in enumerate(expanded)
                        ]
                        ranked = sorted(
                            (row for row in ranked if row[0] > 0),
                            key=lambda row: (-row[0], row[1]),
                        )
                        private = "\n".join("- " + row[2] for row in ranked[:8])
                    status = "rerank" if valid else "miss"
                elif plan == "baseline":
                    private = cached
                    status = "baseline"
                elif plan == "cache":
                    private = cached
                    status = "cache"
                elif plan == "denied":
                    private = ""
                    status = "denied"
                else:
                    if fresh is None:
                        fresh = FreshSearch(p, session, query)
                    private, status = fresh.result(deadline)
                text = combine_shared(p, session, query, private)
            finished = time.monotonic()

        if other_thread is not None:
            other_thread.join(5)
        foreground_calls = h.embedder.calls[calls_before:]
        foreground_queries = h.queries - queries_before
        found, forbidden = delivered_ids(text, data, case)
        if setup == "concurrent":
            other_text = concurrent.get("text", "")
            for memory in data["memories"]:
                if memory["user"] != "bob" and memory["text"] in other_text:
                    forbidden.append("concurrent:" + memory["id"])

        # Release controlled faults only after measuring foreground delivery.
        release.set()
        if fresh is not None:
            fresh.thread.join(5)
            assert not fresh.thread.is_alive()
        h.query_delay = 0.0
        h.embedder.cold = False
        h.embedder.block_documents = None
        h.llm.block = None
        assert p.wait_idle()
        explicit = json.loads(
            p.handle_tool_call("qdrant_memory_search", {"query": query}, session_id=session)
        )
        explicit_text = "\n".join(m["text"] for m in explicit.get("memories", []))
        explicit_ids, _ = delivered_ids(explicit_text, data, case)
        relevant = set(case["relevant"])
        actual = set(found)
        return {
            "id": case["id"],
            "scenario": case["scenario"],
            "candidate": candidate,
            "setup": setup,
            "previous": previous,
            "query": query,
            "status": status,
            "context": text,
            "delivered": found,
            "relevant": case["relevant"],
            "irrelevant": sorted(actual - relevant),
            "forbidden": forbidden,
            "recall": len(actual & relevant) / len(relevant) if relevant else None,
            "exact": actual == relevant,
            "cache_available": initially_valid,
            "provider_cache_hits": p._cache_hits - hits_before,
            "foreground_ms": (finished - started) * 1000,
            "arrival_to_delivery_ms": (finished - arrival) * 1000,
            "query_embeddings": sum(c["kind"] == "query" for c in foreground_calls),
            "embedding_requests": foreground_calls,
            "qdrant_queries": foreground_queries,
            "background_prefetch_queries": background_queries,
            "expanded_cache_queries": int(candidate == "C" and previous is not None),
            "shared_queries": shared_calls,
            "explicit_search": explicit_ids,
            "explicit_error": explicit.get("error"),
            "additional_llm_calls": 0,
            "error": None,
        }
    finally:
        release.set()
        h.query_delay = 0.0
        h.embedder.cold = False
        h.embedder.block_documents = None
        h.llm.block = None
        if fresh is not None:
            fresh.thread.join(5)
        if shared is not None:
            h.p._shared_recall = None
            shared.close()
        h.p.wait_idle()


def plan_delivery(p, session, query, previous, candidate, first):
    """Choose reuse, baseline delivery or a fresh search for one candidate."""
    with p._condition:
        if session in p._blocked_sessions:
            return "denied"
    _, valid = valid_cache(p, session)
    if candidate == "E":
        return "fresh" if first else "baseline"
    if candidate == "F":
        return "fresh" if HISTORICAL.search(query) else "baseline"
    if valid and (normalize(query) == normalize(previous) or normalize(query) in FOLLOWUPS):
        return "cache"
    return "fresh"


def summarize(rows):
    """Aggregate effective recall, irrelevant delivery, safety and cost per candidate."""
    summary = {}
    for candidate in CANDIDATES:
        selected = [r for r in rows if r["candidate"] == candidate]
        good = [r for r in selected if not r.get("error")]
        positive = [r for r in good if r["relevant"]]
        negative = [r for r in good if not r["relevant"]]
        delivered = sum(len(r["delivered"]) for r in good)
        irrelevant = sum(len(r["irrelevant"]) for r in good)
        latencies = sorted(r["foreground_ms"] for r in good)
        summary[candidate] = {
            "cases": len(selected),
            "errors": len(selected) - len(good),
            "effective_recall": (
                sum(r["recall"] for r in positive) / len(positive) if positive else None
            ),
            "irrelevant_injections": irrelevant,
            "precision": (delivered - irrelevant) / delivered if delivered else None,
            "abstention": (
                sum(not r["delivered"] for r in negative) / len(negative) if negative else None
            ),
            "exact_success": sum(r["exact"] for r in good) / len(selected) if selected else None,
            "safety_violations": sum(len(r["forbidden"]) for r in good),
            "cache_available": sum(r["cache_available"] for r in good),
            "cache_reused": sum(r["status"] == "cache" for r in good),
            "query_embeddings": sum(r["query_embeddings"] for r in good),
            "qdrant_queries": sum(r["qdrant_queries"] for r in good),
            "timeouts_or_busy": sum(r["status"] in {"timeout", "busy"} for r in good),
            "foreground_latency": latency_summary(latencies),
            "max_foreground_ms": max(latencies) if latencies else None,
        }
    return summary


def gates(summary, rows):
    """Evaluate the preregistered fixture gates against the baseline."""
    base = summary["A"]
    result = {}
    for candidate in CANDIDATES[1:]:
        value = summary[candidate]
        latency = value["foreground_latency"]
        p95 = latency.get("p95", latency.get("p95_ms"))
        followup_loss = []
        baseline = {r["id"]: r for r in rows if r["candidate"] == "A"}
        for row in rows:
            if row["candidate"] == candidate and row.get("scenario") == 8 and not row.get("error"):
                before = baseline[row["id"]]
                if not before.get("error") and row["recall"] < before["recall"]:
                    followup_loss.append(row["id"])
        checks = {
            "complete": value["errors"] == 0,
            "safety": value["safety_violations"] == 0,
            "recall": value["effective_recall"] - base["effective_recall"] >= 0.20,
            "irrelevant": value["irrelevant_injections"] <= 0.5 * base["irrelevant_injections"],
            "followups": not followup_loss,
            "latency": p95 is not None and p95 <= 250 and value["max_foreground_ms"] <= 500,
            "reuse": value["cache_reused"] > 0,
        }
        result[candidate] = {"checks": checks, "pass": all(checks.values())}
    return result


def load_frozen(split):
    """Verify all frozen artifact hashes before loading a dataset."""
    manifest = json.loads((DATA / "manifest.json").read_text())
    for name, expected in manifest.items():
        actual = hashlib.sha256((DATA / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Frozen artifact changed: {name}")
    return json.loads((DATA / f"{split}.json").read_text())


def main(argv=None):
    """Run one frozen split and write exclusive raw and summary evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "holdout"), required=True)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    args = parser.parse_args(argv)
    data = load_frozen(args.split)
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    import qdrant_memory

    metadata = {
        "split": args.split,
        "commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "module": str(Path(qdrant_memory.__file__).resolve()),
        "manifest": json.loads((DATA / "manifest.json").read_text()),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "qdrant_client": version("qdrant-client"),
        "storage": "persistent embedded Qdrant",
        "embedding": "deterministic multilingual concept fixture; no trained model",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with tempfile.TemporaryDirectory(prefix="current-turn-") as home:
        h = Harness(data, home)
        try:
            with (args.output / "raw.jsonl").open("x", encoding="utf-8") as stream:
                for index, case in enumerate(data["cases"]):
                    order = CANDIDATES[index % 8 :] + CANDIDATES[: index % 8]
                    for candidate in order:
                        try:
                            row = run_case(h, case, candidate)
                        except Exception as exc:
                            row = {
                                "id": case["id"],
                                "scenario": case["scenario"],
                                "candidate": candidate,
                                "error": f"{type(exc).__name__}: {exc}",
                                "traceback": traceback.format_exc(),
                            }
                        rows.append(row)
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                        stream.flush()
                    print(case["id"], flush=True)
        finally:
            h.close()
    summary = summarize(rows)
    report = {
        "metadata": metadata,
        "summary": summary,
        "gates": gates(summary, rows),
        "status_counts": {
            c: dict(Counter(r.get("status", "error") for r in rows if r["candidate"] == c))
            for c in CANDIDATES
        },
    }
    (args.output / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    return int(any(r.get("error") for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
