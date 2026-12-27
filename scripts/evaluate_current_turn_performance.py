"""Measure baseline recall, writer contention, queueing and cache memory on synthetic data."""

import argparse
import json
import pickle
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

from qdrant_memory.quality_metrics import latency_summary
from scripts.evaluate_current_turn import Harness, load_frozen


def elapsed_ms(start):
    """Return elapsed wall time in milliseconds."""
    return (time.monotonic() - start) * 1000


def main():
    """Run controlled performance probes and save raw measurements exclusively."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    data = load_frozen("development")
    report = {
        "evidence": "Real provider, SQLite and embedded Qdrant with deterministic embeddings.",
        "simulated": ["slow embedding", "slow Qdrant query", "slow extraction"],
    }
    with tempfile.TemporaryDirectory(prefix="current-turn-performance-") as home:
        h = Harness(data, home)
        p = h.p
        try:
            session = "performance"
            p.on_session_switch(session, user_id="alice", reset=True)
            p.on_turn_start(1, "Atlas database", author_id="alice")

            # Instrument actual ledger statements and Runtime lock ownership.
            statements = []
            p.ledger.db.set_trace_callback(
                lambda sql: (
                    statements.append(sql.strip().split(None, 1)[0].upper())
                    if sql.strip()
                    else None
                )
            )
            observations = []
            original_embed = h.embedder.embed_query
            original_query = p.store.client.query_points
            delays = {"embedding": 0.0, "qdrant": 0.0}

            def embed(text):
                """Measure query embedding and whether this thread owns the Runtime lock."""
                start = time.monotonic()
                owned = p.runtime.lock._is_owned()
                if delays["embedding"]:
                    time.sleep(delays["embedding"])
                try:
                    return original_embed(text)
                finally:
                    observations.append(
                        {"kind": "embedding", "ms": elapsed_ms(start), "runtime_lock": owned}
                    )

            def query(*a, **kw):
                """Measure Qdrant queries and whether this thread owns the Runtime lock."""
                start = time.monotonic()
                owned = p.runtime.lock._is_owned()
                if delays["qdrant"]:
                    time.sleep(delays["qdrant"])
                try:
                    return original_query(*a, **kw)
                finally:
                    observations.append(
                        {"kind": "qdrant", "ms": elapsed_ms(start), "runtime_lock": owned}
                    )

            h.embedder.embed_query = embed
            p.store.client.query_points = query

            queue_rows = []
            original_next = p._next_job

            # The worker already calls the bound method? It resolves self._next_job each loop.
            # Record queue timestamps by wrapping the underlying queue entries is unnecessary:
            # inspect the deque immediately before the original pop.
            def next_job():
                """Measure time spent waiting in the provider's serial queue."""
                with p._condition:
                    while not p._jobs and p._accepting:
                        p._condition.wait()
                    queued = p._jobs[0] if p._jobs else None
                    job = original_next()
                    if job is not None and queued is not None:
                        queue_rows.append(
                            {"kind": job[1], "wait_ms": (time.monotonic() - queued[3]) * 1000}
                        )
                    return job

            p._next_job = next_job

            foreground = []
            before_calls = len(h.embedder.calls)
            statements.clear()
            for _ in range(10):
                p.queue_prefetch("Atlas database", session_id=session)
                assert p.wait_idle()
                start = time.monotonic()
                text = p.prefetch("Atlas database", session_id=session)
                foreground.append(elapsed_ms(start))
                assert text
            report["repeated_turns"] = {
                "turns": 10,
                "foreground_ms": foreground,
                "foreground_summary": latency_summary(foreground),
                "query_embeddings": sum(
                    c["kind"] == "query" for c in h.embedder.calls[before_calls:]
                ),
                "duplicate_query_embeddings": sum(
                    n - 1
                    for n in Counter(
                        c["text"] for c in h.embedder.calls[before_calls:] if c["kind"] == "query"
                    ).values()
                ),
                "ledger_statements": dict(Counter(statements)),
            }

            statements.clear()
            start = time.monotonic()
            p.prefetch("Atlas database", session_id=session)
            report["single_cached_prefetch"] = {
                "ms": elapsed_ms(start),
                "ledger_statements": dict(Counter(statements)),
            }
            statements.clear()
            start = time.monotonic()
            p.on_turn_start(2, "Atlas database", author_id="alice")
            report["turn_start"] = {
                "ms": elapsed_ms(start),
                "ledger_statements": dict(Counter(statements)),
            }
            statements.clear()
            start = time.monotonic()
            p.sync_turn("A transient synthetic question.", "ack", session_id=session)
            sync_ms = elapsed_ms(start)
            assert p.wait_idle()
            report["sync_turn"] = {
                "admission_ms": sync_ms,
                "through_idle_ms": elapsed_ms(start),
                "ledger_statements": dict(Counter(statements)),
            }

            # Slow network calls hold the same Runtime lock used by explicit tools.
            for label, key in (("embedding", "embedding"), ("qdrant", "qdrant")):
                delays[key] = 0.2
                entered = threading.Event()
                target = h.embedder if key == "embedding" else p.store.client
                name = "embed_query" if key == "embedding" else "query_points"
                wrapped = getattr(target, name)

                def signal(*a, _wrapped=wrapped, _entered=entered, **kw):
                    """Signal that the delayed service call has started."""
                    _entered.set()
                    return _wrapped(*a, **kw)

                setattr(target, name, signal)
                p.queue_prefetch("Atlas database", session_id=session)
                assert entered.wait(5)
                start = time.monotonic()
                cached = p.prefetch("Atlas database", session_id=session)
                foreground_ms = elapsed_ms(start)
                start = time.monotonic()
                with p.runtime.lock:
                    lock_wait = elapsed_ms(start)
                assert p.wait_idle()
                setattr(target, name, wrapped)
                delays[key] = 0.0
                report["slow_" + label] = {
                    "simulated_delay_ms": 200,
                    "foreground_ms": foreground_ms,
                    "foreground_empty": not cached,
                    "runtime_lock_wait_ms": lock_wait,
                }

            # Extraction blocks explicit search, while cached private delivery stays independent.
            p.queue_prefetch("Atlas database", session_id=session)
            assert p.wait_idle()
            entered, release = threading.Event(), threading.Event()
            h.llm.block = (entered, release)
            p.sync_turn("Another transient synthetic question.", "ack", session_id=session)
            assert entered.wait(5)
            start = time.monotonic()
            cached = p.prefetch("Atlas database", session_id=session)
            cached_ms = elapsed_ms(start)
            explicit = {}

            def explicit_search():
                """Measure explicit search waiting for background extraction."""
                began = time.monotonic()
                explicit["result"] = p.handle_tool_call(
                    "qdrant_memory_search", {"query": "Atlas database"}, session_id=session
                )
                explicit["ms"] = elapsed_ms(began)

            thread = threading.Thread(target=explicit_search)
            thread.start()
            stale_before = len(h.embedder.calls)
            for index in range(5):
                p.queue_prefetch(f"Atlas database stale {index}", session_id=session)
            time.sleep(0.2)
            blocked = thread.is_alive()
            release.set()
            thread.join(5)
            assert p.wait_idle()
            h.llm.block = None
            stale_calls = [
                c["text"] for c in h.embedder.calls[stale_before:] if c["kind"] == "query"
            ]
            report["extraction"] = {
                "cached_foreground_ms": cached_ms,
                "cached_foreground_nonempty": bool(cached),
                "explicit_search_blocked_after_200_ms": blocked,
                "explicit_search_ms": explicit.get("ms"),
                "queued_prefetch_embeddings": stale_calls,
                "final_cache_nonempty": session in p._cache,
            }

            # Switch sessions while a background search is in flight.
            entered, release = threading.Event(), threading.Event()
            original_search = p.store.search

            def paused(*a, **kw):
                """Pause a background search after retrieving its records."""
                result = original_search(*a, **kw)
                entered.set()
                release.wait(5)
                return result

            p.store.search = paused
            p.queue_prefetch("Atlas database", session_id=session)
            assert entered.wait(5)
            p.on_session_switch("after-switch")
            release.set()
            assert p.wait_idle()
            p.store.search = original_search
            report["session_switch"] = {
                "cache_entries_after_late_search": len(p._cache),
                "delivery": p.prefetch("Atlas database", session_id="after-switch"),
            }

            # Measure retained cache data across many sessions.
            memory_rows = []
            for count in (1, 10, 50):
                with p._condition:
                    p._cache.clear()
                for index in range(count):
                    p.queue_prefetch("Atlas database", session_id=f"memory-{index}")
                assert p.wait_idle()
                with p._condition:
                    memory_rows.append(
                        {
                            "sessions": len(p._cache),
                            "serialized_cache_bytes": len(pickle.dumps(p._cache)),
                        }
                    )
            report["cache_memory"] = memory_rows

            # Shutdown drops queued prefetch jobs; an active search cannot publish afterward.
            entered, release = threading.Event(), threading.Event()
            p.store.search = paused
            p.queue_prefetch("Atlas database", session_id="after-switch")
            assert entered.wait(5)
            for index in range(3):
                p.queue_prefetch(f"shutdown stale {index}", session_id="after-switch")
            before = len(h.embedder.calls)
            closer = threading.Thread(target=p.shutdown)
            closer.start()
            deadline = time.monotonic() + 5
            while p.lifecycle_state == "READY" and time.monotonic() < deadline:
                time.sleep(0.005)
            release.set()
            closer.join(10)
            report["shutdown"] = {
                "state": p.lifecycle_state,
                "query_embeddings_after_release": [
                    c["text"] for c in h.embedder.calls[before:] if c["kind"] == "query"
                ],
                "delivery": p.prefetch("Atlas database", session_id="after-switch"),
            }
            h.p = None
            report["service_calls"] = observations
            report["service_summary"] = {
                kind: latency_summary([o["ms"] for o in observations[:20] if o["kind"] == kind])
                for kind in ("embedding", "qdrant")
            }
            report["queue"] = queue_rows
            report["queue_summary"] = latency_summary([q["wait_ms"] for q in queue_rows])
        finally:
            h.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {k: v for k, v in report.items() if k not in {"service_calls", "queue"}}, indent=2
        )
    )


if __name__ == "__main__":
    main()
