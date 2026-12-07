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
    CUTOFFS,
    binary_ndcg,
    dataset_rows,
    publish_json,
    ranked_memory_ids,
    reciprocal_rank,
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


def metrics(retrieved, relevant):
    """Score a depth-10 ranking at K=1, 3, 5, 8 and 10. Legacy mrr is MRR@10."""
    scored = {}
    for k in CUTOFFS:
        matched = relevant.intersection(retrieved[:k])
        scored[f"recall_at_{k}"] = len(matched) / len(relevant)
        scored[f"hit_rate_at_{k}"] = int(bool(matched))
        # Requested-slot denominator. This corpus is larger than K.
        scored[f"precision_at_{k}"] = len(matched) / k
        scored[f"mrr_at_{k}"] = reciprocal_rank(retrieved[:k], relevant)
        scored[f"ndcg_at_{k}"] = binary_ndcg(retrieved, relevant, k)
    scored["mrr"] = scored["mrr_at_10"]
    return scored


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
            home, {"qdrant": {"mode": "embedded"}, "search": {"top_k": 10, "candidate_k": 24}}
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
                    hits = store.search(query[name], scope, top_k=10)
                    elapsed = (time.monotonic() - started) * 1000
                    retrieved = ranked_memory_ids(hits, names)
                    sample = metrics(retrieved, relevant)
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
                "retrieval": (
                    "unchanged dense pipeline, requested top_k 10, production top_k 8, "
                    "no reranker; metrics include K=1,3,5,8,10"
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
