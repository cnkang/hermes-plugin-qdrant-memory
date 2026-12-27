"""Measure queued background prefetch with deterministic synthetic embeddings."""

import argparse
import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import qdrant_memory
from qdrant_memory.config import DEFAULTS, merge
from qdrant_memory.provider import QdrantMemoryProvider
from tests.helpers import LLM, Embedder


class MeasuredEmbedder(Embedder):
    """Count query embeddings and apply a fixed simulated delay."""

    def __init__(self, delay):
        """Initialize counters and the simulated embedding delay."""
        self.delay = delay
        self.queries = []
        self.block = None

    def embed_query(self, text):
        """Record and optionally delay one query embedding."""
        self.queries.append(text)
        if self.block is not None and text == "cats active":
            entered, release = self.block
            entered.set()
            if not release.wait(10):
                raise TimeoutError("benchmark gate was not released")
        if self.delay:
            time.sleep(self.delay)
        return super().embed_query(text)


def run(delay, count):
    """Queue a burst behind one active search and measure draining and durable writes."""
    with tempfile.TemporaryDirectory(prefix="prefetch-benchmark-") as home:
        embedder = MeasuredEmbedder(delay)
        cfg = merge(DEFAULTS, {"embedding": {"dimensions": 3}})
        p = QdrantMemoryProvider(
            plugin_context=SimpleNamespace(llm=LLM()), embedder=embedder, overrides=cfg
        )
        p.initialize("first", hermes_home=home)
        entered, release = threading.Event(), threading.Event()
        try:
            assert p.wait_idle()
            embedder.queries.clear()
            searches = []
            original = p.store.client.query_points

            def query_points(*args, **kwargs):
                """Count Qdrant searches performed by the provider."""
                searches.append(1)
                return original(*args, **kwargs)

            p.store.client.query_points = query_points
            embedder.block = (entered, release)
            p.queue_prefetch("cats active", session_id="first")
            assert entered.wait(10)
            for index in range(count):
                p.queue_prefetch(f"cats superseded {index}", session_id="first")
            p.sync_turn("cats durable first", "ack", session_id="first")
            p.sync_turn("cats durable second", "ack", session_id="first")
            p.queue_prefetch("cats latest", session_id="first")
            p.queue_prefetch("dogs other session", session_id="second")
            started = time.monotonic()
            release.set()
            assert p.wait_idle(60)
            elapsed = (time.monotonic() - started) * 1000
            burst = {
                "drain_ms": elapsed,
                "query_embeddings": len(embedder.queries),
                "qdrant_queries": len(searches),
                "queries": list(embedder.queries),
                "first_cache": p.prefetch("cats latest", session_id="first"),
                "second_cache": p.prefetch("dogs", session_id="second"),
                "events": p.ledger.stats()["events"],
            }
            before = len(embedder.queries)
            started = time.monotonic()
            for _ in range(5):
                p.queue_prefetch("cats latest", session_id="first")
                assert p.wait_idle(60)
            burst["sequential_identical"] = {
                "turns": 5,
                "query_embeddings": len(embedder.queries) - before,
                "ms": (time.monotonic() - started) * 1000,
            }
            return burst
        finally:
            release.set()
            p.shutdown()


def main():
    """Run repeated measurements and write a new evidence file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--delay-ms", type=float, default=10)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    root = Path(__file__).resolve().parents[1]
    report = {
        "commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip(),
        "module": str(Path(qdrant_memory.__file__).resolve()),
        "evidence": "Real provider and embedded Qdrant; deterministic embeddings with simulated delay.",
        "delay_ms": args.delay_ms,
        "superseded_jobs": args.count,
        "runs": [run(args.delay_ms / 1000, args.count) for _ in range(args.repeats)],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    for row in report["runs"]:
        print(
            json.dumps(
                {
                    key: row[key]
                    for key in (
                        "drain_ms",
                        "query_embeddings",
                        "qdrant_queries",
                        "events",
                        "sequential_identical",
                    )
                }
            )
        )


if __name__ == "__main__":
    main()
