"""Evaluate real embedding retrieval against a labeled synthetic pilot dataset."""

import argparse
import json
import platform
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_memory.config import DEFAULTS, embedding_config, load_config
from qdrant_memory.embedding import build_embedder
from qdrant_memory.models import Scope, normalize, payload, point_id
from qdrant_memory.qdrant_store import QdrantStore, build_client
from qdrant_memory.quality_metrics import latency_summary

# Headline comparisons, including legacy mrr, use the production search defaults.
PRODUCTION_TOP_K = DEFAULTS["search"]["top_k"]
PRODUCTION_CANDIDATE_K = DEFAULTS["search"]["candidate_k"]
# K=10 stays reportable from a deeper ranking. It is not the production comparison.
METRIC_CUTOFFS = (1, 3, 5, 8, 10)


def disposable_search_settings():
    """Return the production search depth and candidate depth."""
    return {"top_k": PRODUCTION_TOP_K, "candidate_k": PRODUCTION_CANDIDATE_K}


def metric_fields():
    """List aggregate metric names. Legacy mrr is the production cutoff."""
    fields = [
        f"{name}_at_{k}"
        for name in ("recall", "precision", "hit_rate", "mrr")
        for k in METRIC_CUTOFFS
    ]
    fields.append("mrr")
    return fields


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


def score_ranking(retrieved, relevant, corpus_size=None):
    """Score one labeled ranking. Legacy ``mrr`` is MRR at production ``top_k``."""
    relevant = set(relevant)
    if not relevant:
        raise ValueError("Ranking metrics require nonempty relevance labels")
    sample = {}
    for cutoff in METRIC_CUTOFFS:
        window = retrieved[:cutoff]
        matched = relevant.intersection(window)
        sample[f"recall_at_{cutoff}"] = len(matched) / len(relevant)
        sample[f"hit_rate_at_{cutoff}"] = int(bool(matched))
        if corpus_size is not None:
            sample[f"precision_at_{cutoff}"] = len(matched) / min(cutoff, corpus_size)
        sample[f"mrr_at_{cutoff}"] = reciprocal_rank(window, relevant)
    sample["mrr"] = sample[f"mrr_at_{PRODUCTION_TOP_K}"]
    return sample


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
        # Ask for every documented cutoff. Production comparison still slices at K=8.
        hits = store.search(query["query"], scope, top_k=max(METRIC_CUTOFFS))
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
        sample = {
            "category": query.get("category") or "uncategorized",
            **score_ranking(retrieved, relevant, corpus_size=len(rows)),
        }
        samples.append(sample)
    latencies.sort()

    def summarize(items):
        """Summarize retrieval quality for the supplied labeled query samples."""
        return {
            "queries": len(items),
            **{
                metric: sum(item[metric] for item in items) / len(items) if items else None
                for metric in metric_fields()
            },
        }

    categories = sorted({sample["category"] for sample in samples})
    timing = latency_summary(latencies)
    scores = sorted(item["top1_score"] for item in abstentions if item["top1_score"] is not None)
    score_summary = latency_summary(scores)

    return {
        "memories": len(rows),
        "production_top_k": PRODUCTION_TOP_K,
        "metric_cutoffs": list(METRIC_CUTOFFS),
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
            home, {"qdrant": {"mode": "embedded"}, "search": disposable_search_settings()}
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
                    "guarantee. Legacy mrr is MRR at production top_k. Other cutoffs, "
                    "including K=10, are diagnostic."
                ),
            )
            print(json.dumps(result, indent=2))
        finally:
            store.close()
            embedder.close()


if __name__ == "__main__":
    main()
