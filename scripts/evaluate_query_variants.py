"""Compare broad and focused queries on one corpus without changing retrieval defaults."""

import argparse
import json
import platform
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_memory.config import embedding_config, load_config
from qdrant_memory.embedding import build_embedder
from qdrant_memory.models import Scope, payload, point_id
from qdrant_memory.qdrant_store import QdrantStore, build_client
from scripts.evaluate import (
    METRIC_CUTOFFS,
    PRODUCTION_TOP_K,
    dataset_rows,
    disposable_search_settings,
    publish_json,
    ranked_memory_ids,
    score_ranking,
    series_summary,
    validate_corpus,
    validate_ids,
    validate_relevance,
    validate_text,
)

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = ("broad", "focused")


def validate(corpus, variants):
    """Reject unusable labels before any store mutation."""
    known = validate_corpus(corpus)
    queries = dataset_rows(variants, "queries")
    validate_ids([query.get("id") for query in queries], "Variant query IDs")
    for index, query in enumerate(queries, 1):
        location = f"Variant query {index}"
        validate_relevance(query, known, location)
        for name in VARIANTS:
            validate_text(query, name, location)


def metrics(retrieved, relevant, corpus_size=None):
    """Score documented cutoffs. Legacy mrr is MRR at production top_k."""
    return score_ranking(retrieved, relevant, corpus_size=corpus_size)


def main(argv=None):
    """Run each variant against a disposable store and report per-variant metrics."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--corpus", type=Path, default=ROOT / "tests/fixtures/retrieval-scale-v1.json"
    )
    parser.add_argument(
        "--variants", type=Path, default=ROOT / "tests/fixtures/query-construction-v1.json"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    variants = json.loads(args.variants.read_text(encoding="utf-8"))
    validate(corpus, variants)
    scope = Scope("query-construction", "hermes")
    with tempfile.TemporaryDirectory(prefix="hermes-qdrant-query-variants-") as home:
        cfg = load_config(
            home, {"qdrant": {"mode": "embedded"}, "search": disposable_search_settings()}
        )
        embedder = build_embedder(None, cfg)
        store = QdrantStore(build_client(cfg), cfg, embedder)
        try:
            store.initialize()
            rows = [
                (
                    point_id(scope, "manual_tool", memory["id"]),
                    payload(memory["text"], scope, "manual_tool"),
                )
                for memory in corpus["memories"]
            ]
            names = {
                point_id(scope, "manual_tool", memory["id"]): memory["id"]
                for memory in corpus["memories"]
            }
            store.upsert(rows)
            results = {name: {"samples": [], "latencies": []} for name in VARIANTS}
            detail = []
            for query in variants["queries"]:
                relevant = set(query["relevant_ids"])
                row = {"id": query["id"]}
                for name in VARIANTS:
                    started = time.monotonic()
                    hits = store.search(query[name], scope, top_k=max(METRIC_CUTOFFS))
                    elapsed = (time.monotonic() - started) * 1000
                    retrieved = ranked_memory_ids(hits, names)
                    sample = metrics(retrieved, relevant, corpus_size=len(rows))
                    results[name]["samples"].append(sample)
                    results[name]["latencies"].append(elapsed)
                    row[name] = {
                        "query": query[name],
                        "top1": retrieved[0] if retrieved else None,
                        **sample,
                    }
                detail.append(row)
            summary = {}
            for name, data in results.items():
                summary[name] = {
                    "queries": len(data["samples"]),
                    **{
                        metric: sum(sample[metric] for sample in data["samples"])
                        / len(data["samples"])
                        for metric in data["samples"][0]
                    },
                    **series_summary(data["latencies"]),
                }
            report = {
                "corpus_memories": len(rows),
                "queries": len(variants["queries"]),
                "variants": summary,
                "detail": detail,
                "embedding": {
                    key: embedding_config(cfg)[key] for key in ("provider", "model", "dimensions")
                },
                "embedding_fingerprint": embedder.fingerprint,
                "platform": platform.platform(),
                "python": platform.python_version(),
                "production_top_k": PRODUCTION_TOP_K,
                "metric_cutoffs": list(METRIC_CUTOFFS),
                "retrieval": (
                    "unchanged dense pipeline, production top_k "
                    f"{PRODUCTION_TOP_K}, metrics at 1, 3, 5, 8 and 10, no reranker"
                ),
                "note": (
                    "Synthetic corpus and queries; no answer terms appear in either variant. "
                    "Latency here is one search pass per variant. Stage splits and the warm "
                    "repeat are recorded by evaluate.py, not by this script."
                ),
            }
            text = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                publish_json(args.output, text)
                print(json.dumps({"variants": summary, "out": str(args.output)}))
            else:
                print(text)
        finally:
            store.close()
            embedder.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
