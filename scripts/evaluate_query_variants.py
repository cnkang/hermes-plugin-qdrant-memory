"""Compare broad and focused queries on one corpus without changing retrieval defaults."""

import argparse
import hashlib
import json
import platform
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_memory.config import embedding_config, load_config
from qdrant_memory.embedding import build_embedder
from qdrant_memory.models import Scope, payload, point_id
from qdrant_memory.qdrant_store import QdrantStore, build_client
from scripts.evaluate import (
    CUTOFFS,
    DIAGNOSTIC_TOP_K,
    METRIC_SCHEMA_VERSION,
    PRODUCTION_CANDIDATE_K,
    PRODUCTION_TOP_K,
    binary_ndcg,
    dataset_rows,
    ollama_residency,
    publish_json,
    ranked_memory_ids,
    reciprocal_rank,
    search_at_depths,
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
    """Score all supported cutoffs. Legacy mrr retains MRR@10 semantics."""
    scored = {}
    for k in CUTOFFS:
        matched = relevant.intersection(retrieved[:k])
        scored[f"recall_at_{k}"] = len(matched) / len(relevant)
        scored[f"hit_rate_at_{k}"] = int(bool(matched))
        # Historical query-variant precision uses the requested-slot denominator.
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
    parser.add_argument("--embedding-url", help="Override the evaluation-only embedding endpoint")
    args = parser.parse_args(argv)
    corpus_bytes = args.corpus.read_bytes()
    variants_bytes = args.variants.read_bytes()
    corpus = json.loads(corpus_bytes.decode("utf-8"))
    variants = json.loads(variants_bytes.decode("utf-8"))
    validate(corpus, variants)
    scope = Scope("query-construction", "hermes")
    with tempfile.TemporaryDirectory(prefix="hermes-qdrant-query-variants-") as home:
        cfg = load_config(
            home,
            {
                "qdrant": {"mode": "embedded"},
                "search": {"top_k": PRODUCTION_TOP_K, "candidate_k": PRODUCTION_CANDIDATE_K},
                **({"embedding": {"base_url": args.embedding_url}} if args.embedding_url else {}),
            },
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
            results = {
                name: {
                    "production_samples": [],
                    "diagnostic_samples": [],
                    "production_latencies": [],
                    "diagnostic_latencies": [],
                }
                for name in VARIANTS
            }
            detail = []
            comparison_cases = {name: [] for name in VARIANTS}
            for index, query in enumerate(variants["queries"], 1):
                relevant = set(query["relevant_ids"])
                row = {"id": query["id"]}
                for name in VARIANTS if index % 2 else reversed(VARIANTS):
                    (production_hits, production_elapsed), (diagnostic_hits, diagnostic_elapsed) = (
                        search_at_depths(
                            store,
                            scope,
                            query[name],
                            production_first=index % 4 in (1, 2),
                        )
                    )
                    production_retrieved = ranked_memory_ids(production_hits, names)
                    diagnostic_retrieved = ranked_memory_ids(diagnostic_hits, names)

                    production_sample = metrics(production_retrieved, relevant)
                    diagnostic_sample = metrics(diagnostic_retrieved, relevant)
                    production_metrics = {
                        key: value
                        for key, value in production_sample.items()
                        if key != "mrr" and not key.endswith("_at_10")
                    }
                    results[name]["production_samples"].append(production_sample)
                    results[name]["diagnostic_samples"].append(diagnostic_sample)
                    results[name]["production_latencies"].append(production_elapsed)
                    results[name]["diagnostic_latencies"].append(diagnostic_elapsed)
                    comparison_cases[name].append(
                        {
                            "query_id": query["id"],
                            "same_top_8": production_retrieved
                            == diagnostic_retrieved[:PRODUCTION_TOP_K],
                            "production_top_8": production_retrieved,
                            "diagnostic_top_10_prefix_8": diagnostic_retrieved[:PRODUCTION_TOP_K],
                            "diagnostic_ranks_9_10": diagnostic_retrieved[
                                PRODUCTION_TOP_K:DIAGNOSTIC_TOP_K
                            ],
                        }
                    )
                    row[name] = {
                        "query": query[name],
                        "top1": production_retrieved[0] if production_retrieved else None,
                        **production_metrics,
                        "recall_at_10": diagnostic_sample["recall_at_10"],
                        "hit_rate_at_10": diagnostic_sample["hit_rate_at_10"],
                        "precision_at_10": diagnostic_sample["precision_at_10"],
                        "mrr_at_10": diagnostic_sample["mrr_at_10"],
                        "ndcg_at_10": diagnostic_sample["ndcg_at_10"],
                        "mrr": diagnostic_sample["mrr"],
                        "production_metrics": production_metrics,
                        "diagnostic_metrics": diagnostic_sample,
                        "production_latency_ms": production_elapsed,
                        "diagnostic_latency_ms": diagnostic_elapsed,
                    }
                detail.append(row)
            summary = {}
            for name, data in results.items():
                production = data["production_samples"]
                diagnostic = data["diagnostic_samples"]
                production_metrics = {
                    key: sum(sample[key] for sample in production) / len(production)
                    for key in production[0]
                    if key != "mrr" and not key.endswith("_at_10")
                }
                diagnostic_metrics = {
                    key: sum(sample[key] for sample in diagnostic) / len(diagnostic)
                    for key in diagnostic[0]
                }
                # Keep the legacy unqualified MRR field as MRR@10.
                summary[name] = {
                    "queries": len(production),
                    **production_metrics,
                    "recall_at_10": diagnostic_metrics["recall_at_10"],
                    "hit_rate_at_10": diagnostic_metrics["hit_rate_at_10"],
                    "precision_at_10": diagnostic_metrics["precision_at_10"],
                    "mrr_at_10": diagnostic_metrics["mrr_at_10"],
                    "ndcg_at_10": diagnostic_metrics["ndcg_at_10"],
                    "mrr": diagnostic_metrics["mrr"],
                    **series_summary(data["production_latencies"]),
                    "production_metrics": production_metrics,
                    "diagnostic_metrics": diagnostic_metrics,
                    "production_search_latency": series_summary(data["production_latencies"]),
                    "diagnostic_search_latency": series_summary(data["diagnostic_latencies"]),
                }
            pipeline = embedding_config(cfg)
            report = {
                "corpus_memories": len(rows),
                "corpus_sha256": hashlib.sha256(corpus_bytes).hexdigest(),
                "variants_sha256": hashlib.sha256(variants_bytes).hexdigest(),
                "queries": len(variants["queries"]),
                "metric_schema_version": METRIC_SCHEMA_VERSION,
                "metric_cutoffs": list(CUTOFFS),
                "precision_denominator": "requested cutoff",
                "search_order": (
                    "variant order alternates on every query, depth order on every two queries"
                ),
                "search_depth": {
                    "production_default": PRODUCTION_TOP_K,
                    "requested_production_depth": PRODUCTION_TOP_K,
                    "diagnostic_depth": DIAGNOSTIC_TOP_K,
                    "candidate_depth": cfg["search"]["candidate_k"],
                    "legacy_mrr_semantics": "MRR@10",
                },
                "depth_comparison": {
                    name: {
                        "compared_queries": len(cases),
                        "same_top_8_count": sum(case["same_top_8"] for case in cases),
                        "different_top_8_count": sum(not case["same_top_8"] for case in cases),
                        "cases": cases,
                    }
                    for name, cases in comparison_cases.items()
                },
                "variants": summary,
                "detail": detail,
                "embedding": {key: pipeline[key] for key in ("provider", "model", "dimensions")},
                "embedding_fingerprint": embedder.fingerprint,
                "ollama_residency_after_queries": ollama_residency(
                    pipeline["base_url"], pipeline["model"]
                ),
                "platform": platform.platform(),
                "python": platform.python_version(),
                "retrieval": "unchanged dense pipeline, separate top_k=8 and top_k=10 requests, no reranker",
                "note": "Synthetic corpus and queries; no answer terms appear in either variant.",
            }
            report["retrieval"] = (
                "unchanged dense pipeline, actual production request top_k 8 plus separate "
                "diagnostic request top_k 10, no reranker"
            )
            report["note"] += " The top-8 and top-10 calls are measured independently."
            text = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                publish_json(args.output, text)
                print(json.dumps({"variants": summary, "out": args.output.name}))
            else:
                print(text)
        finally:
            store.close()
            embedder.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
