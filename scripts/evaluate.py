"""Evaluate real embedding retrieval against a labeled synthetic pilot dataset."""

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
from qdrant_memory.models import Scope, normalize, payload, point_id
from qdrant_memory.qdrant_store import QdrantStore, build_client
from qdrant_memory.quality_metrics import latency_summary


def dataset_rows(dataset, field):
    """Require a nonempty array of objects and report errors by position."""
    if not isinstance(dataset, dict):
        raise ValueError("Dataset must be an object")
    rows = dataset.get(field)
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"Dataset {field} must be a nonempty array")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"Dataset {field} entries must be objects")
    return rows


def validate_ids(identifiers, field):
    """Validate stable, distinct identities without including input values in errors."""
    if any(not isinstance(value, str) or not value.strip() for value in identifiers):
        raise ValueError(f"{field} must contain nonblank string IDs")
    unique = set(identifiers)
    if len(unique) != len(identifiers):
        raise ValueError(f"{field} contains duplicate IDs")
    return unique


def validate_text(row, field, location):
    """Require meaningful text before constructing a payload or query."""
    value = row.get(field)
    if not isinstance(value, str) or not normalize(value):
        raise ValueError(f"{location}.{field} must be nonblank text")


def validate_corpus(dataset):
    """Validate memory rows and return the known IDs."""
    memories = dataset_rows(dataset, "memories")
    known = validate_ids([memory.get("id") for memory in memories], "Dataset memory IDs")
    for index, memory in enumerate(memories, 1):
        validate_text(memory, "text", f"Memory {index}")
    return known


def validate_relevance(query, known, location, *, allow_abstention=False):
    """Validate the labels against the corpus and the abstention policy."""
    relevant = query.get("relevant_ids")
    if not isinstance(relevant, list) or (not relevant and not allow_abstention):
        raise ValueError(f"{location}.relevant_ids must be an array with at least one ID")
    if not validate_ids(relevant, f"{location}.relevant_ids") <= known:
        raise ValueError(f"{location}.relevant_ids contains an unknown memory ID")


def validate_dataset(dataset, *, permit_abstention=True):
    """Validate the ordinary retrieval format, which allows queries without IDs."""
    known = validate_corpus(dataset)
    allow_abstention = permit_abstention and dataset.get("allow_abstention") is True
    for index, query in enumerate(dataset_rows(dataset, "queries"), 1):
        location = f"Dataset query {index}"
        validate_text(query, "query", location)
        category = query.get("category")
        if category is not None and (not isinstance(category, str) or not category.strip()):
            raise ValueError(f"{location}.category must be a nonblank string")
        validate_relevance(query, known, location, allow_abstention=allow_abstention)


def ranked_memory_ids(hits, names):
    """Reject a ranking containing a duplicated or foreign point."""
    ids = [str(hit.id) for hit in hits]
    if not validate_ids(ids, "Search results") <= names.keys():
        raise ValueError("Search returned an identity outside the evaluation corpus")
    return [names[identifier] for identifier in ids]


def reciprocal_rank(retrieved, relevant):
    """Return the reciprocal rank of the first relevant ID, or zero."""
    return next(
        (1 / rank for rank, identifier in enumerate(retrieved, 1) if identifier in relevant), 0
    )


def evaluate(dataset, store, scope):
    """Measure dense retrieval quality and latency against labeled memory/query pairs."""
    validate_dataset(dataset)
    rows = [
        (point_id(scope, "manual_tool", m["id"]), payload(m["text"], scope, "manual_tool"))
        for m in dataset["memories"]
    ]
    names = {point_id(scope, "manual_tool", m["id"]): m["id"] for m in dataset["memories"]}
    store.upsert(rows)
    samples, abstentions, latencies = [], [], []
    for query in dataset["queries"]:
        started = time.monotonic()
        hits = store.search(query["query"], scope, top_k=10)
        latencies.append((time.monotonic() - started) * 1000)
        retrieved = ranked_memory_ids(hits, names)
        relevant = set(query["relevant_ids"])
        if not relevant:
            # No memory answers this query. Record the top score so separability can be
            # studied, but never score it as a recall miss. No abstention threshold exists.
            abstentions.append(
                {
                    "category": query.get("category") or "abstention",
                    "top1_score": hits[0].score if hits else None,
                }
            )
            continue
        sample = {"category": query.get("category") or "uncategorized"}
        for k in (1, 5, 10):
            matched = relevant.intersection(retrieved[:k])
            sample[f"recall_at_{k}"] = len(matched) / len(relevant)
            sample[f"hit_rate_at_{k}"] = int(bool(matched))
        for k in (1, 5):
            sample[f"precision_at_{k}"] = len(relevant & set(retrieved[:k])) / min(k, len(rows))
        sample["mrr_at_5"] = reciprocal_rank(retrieved[:5], relevant)
        sample["mrr_at_10"] = reciprocal_rank(retrieved[:10], relevant)
        sample["mrr"] = sample["mrr_at_10"]
        samples.append(sample)
    latencies.sort()

    def summarize(items):
        """Summarize retrieval quality for the supplied labeled query samples."""
        return {
            "queries": len(items),
            **{
                metric: sum(item[metric] for item in items) / len(items) if items else None
                for metric in (
                    "recall_at_1",
                    "recall_at_5",
                    "recall_at_10",
                    "precision_at_1",
                    "precision_at_5",
                    "hit_rate_at_1",
                    "hit_rate_at_5",
                    "hit_rate_at_10",
                    "mrr_at_5",
                    "mrr_at_10",
                    "mrr",
                )
            },
        }

    categories = sorted({sample["category"] for sample in samples})
    timing = latency_summary(latencies)
    scores = sorted(item["top1_score"] for item in abstentions if item["top1_score"] is not None)
    score_summary = latency_summary(scores)

    return {
        "memories": len(rows),
        **summarize(samples),
        "labeled_queries": len(samples),
        "relevance_quality_measured": bool(samples),
        "abstention_queries": len(abstentions),
        "abstention_top1_score": {
            "samples": score_summary["samples"],
            "p50": score_summary["p50_ms"],
            "p95": score_summary["p95_ms"],
            "max": scores[-1] if scores else None,
            "note": "No calibrated abstention threshold exists; these scores are observational.",
        },
        "by_category": {
            category: summarize([sample for sample in samples if sample["category"] == category])
            for category in categories
        },
        **timing,
        "search_latency_ms_p50": timing["p50_ms"],
        "search_latency_ms_p95": timing["p95_ms"],
        "search_latency_ms_max": latencies[-1] if latencies else None,
        "latency_method": "nearest-rank p50/p95 over per-query search wall time",
    }


def main(argv=None):
    """Run a UTF-8 dataset evaluation in a disposable store and print JSON."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "tests/fixtures/retrieval.json",
    )
    args = parser.parse_args(argv)
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    validate_dataset(dataset)
    with tempfile.TemporaryDirectory(prefix="hermes-qdrant-evaluation-") as home:
        cfg = load_config(
            home, {"qdrant": {"mode": "embedded"}, "search": {"top_k": 10, "candidate_k": 24}}
        )
        embedder = build_embedder(None, cfg)
        store = QdrantStore(build_client(cfg), cfg, embedder)
        try:
            store.initialize()
            result = evaluate(
                dataset,
                store,
                Scope("evaluation", "hermes"),
            )
            result.update(
                embedding={
                    k: embedding_config(cfg)[k] for k in ("provider", "model", "dimensions")
                },
                embedding_fingerprint=embedder.fingerprint,
                platform=platform.platform(),
                python=platform.python_version(),
                dataset=str(args.dataset.name),
                note=(
                    "Synthetic labeled retrieval cases; results are not a production recall "
                    "guarantee."
                ),
            )
            print(json.dumps(result, indent=2))
        finally:
            store.close()
            embedder.close()


if __name__ == "__main__":
    main()
