"""Evaluate real embedding retrieval against a labeled synthetic pilot dataset."""

import argparse
import json
import math
import os
import platform
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_memory.config import DEFAULTS, embedding_config, load_config
from qdrant_memory.embedding import build_embedder
from qdrant_memory.models import Scope, normalize, payload, point_id
from qdrant_memory.percentiles import nearest_rank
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
    fields.extend(f"ndcg_at_{k}" for k in METRIC_CUTOFFS)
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


def binary_ndcg(retrieved, relevant, k):
    """Score binary relevance the same way the shared evaluator scores nDCG@5."""
    top = retrieved[:k]
    dcg = sum(1 / math.log2(rank + 1) for rank, key in enumerate(top, 1) if key in relevant)
    ideal = sum(1 / math.log2(rank + 1) for rank in range(1, min(k, len(relevant)) + 1))
    return dcg / ideal if ideal else 0.0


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
            # min(K, corpus size), not K. Shared evaluation divides by K.
            sample[f"precision_at_{cutoff}"] = len(matched) / min(cutoff, corpus_size)
        sample[f"mrr_at_{cutoff}"] = reciprocal_rank(window, relevant)
        sample[f"ndcg_at_{cutoff}"] = binary_ndcg(retrieved, relevant, cutoff)
    sample["mrr"] = sample[f"mrr_at_{PRODUCTION_TOP_K}"]
    return sample


def series_summary(values):
    """Nearest-rank latency summary plus max, throughput and explicit zero failures."""
    ordered = sorted(values)
    if not ordered:
        return {
            "samples": 0,
            "p50_ms": None,
            "p95_ms": None,
            "p99_ms": None,
            "max_ms": None,
            "failures": 0,
            "timeouts": 0,
            "throughput_per_s": None,
        }
    total_seconds = sum(ordered) / 1000
    return {
        "samples": len(ordered),
        "p50_ms": nearest_rank(ordered, 50),
        "p95_ms": nearest_rank(ordered, 95),
        "p99_ms": nearest_rank(ordered, 99),
        "max_ms": ordered[-1],
        "failures": 0,
        "timeouts": 0,
        "throughput_per_s": len(ordered) / total_seconds if total_seconds > 0 else None,
    }


class TimedEmbedder:
    """Delegate to the real embedder and retain per-call wall times."""

    def __init__(self, inner):
        """Wrap one embedder without changing vectors or pipeline identity."""
        self._inner = inner
        self.dimensions = inner.dimensions
        self.fingerprint = inner.fingerprint
        self.phase = "unspecified"
        self.document_calls = []
        self.query_calls = []

    def embed_documents(self, texts):
        """Time one document batch and return the inner vectors unchanged."""
        started = time.monotonic()
        vectors = self._inner.embed_documents(texts)
        self.document_calls.append(
            {
                "phase": self.phase,
                "texts": len(texts),
                "ms": (time.monotonic() - started) * 1000,
            }
        )
        return vectors

    def embed_query(self, text):
        """Time one query embedding and return the inner vector unchanged."""
        started = time.monotonic()
        vector = self._inner.embed_query(text)
        self.query_calls.append({"phase": self.phase, "ms": (time.monotonic() - started) * 1000})
        return vector

    def close(self):
        """Close the wrapped embedder."""
        self._inner.close()


class TimedClient:
    """Delegate to the Qdrant client and time query and upsert round trips."""

    def __init__(self, inner):
        """Wrap one client without changing request arguments or results."""
        self._inner = inner
        self.phase = "unspecified"
        self.query_calls = []
        self.upsert_calls = []

    @property
    def _client(self):
        """Keep local-engine detection on the inner client, not this wrapper."""
        return getattr(self._inner, "_client", None)

    def __getattr__(self, name):
        """Forward every untimed client method."""
        return getattr(self._inner, name)

    def query_points(self, *args, **kwargs):
        """Time one query_points call."""
        started = time.monotonic()
        result = self._inner.query_points(*args, **kwargs)
        self.query_calls.append({"phase": self.phase, "ms": (time.monotonic() - started) * 1000})
        return result

    def upsert(self, *args, **kwargs):
        """Time one confirmed upsert call."""
        started = time.monotonic()
        result = self._inner.upsert(*args, **kwargs)
        self.upsert_calls.append({"phase": self.phase, "ms": (time.monotonic() - started) * 1000})
        return result

    def close(self):
        """Close the wrapped client."""
        self._inner.close()


def calls_by_phase(calls, phase):
    """Return wall times for one named phase."""
    return [call["ms"] for call in calls if call["phase"] == phase]


def process_memory_kb():
    """Read this process's Linux RSS and high-water mark, or null off Linux."""
    status = Path("/proc/self/status")
    if not status.exists():
        return {"rss_kb": None, "hwm_kb": None}
    values = {}
    for line in status.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            values["rss_kb"] = int(line.split()[1])
        elif line.startswith("VmHWM:"):
            values["hwm_kb"] = int(line.split()[1])
    return {"rss_kb": values.get("rss_kb"), "hwm_kb": values.get("hwm_kb")}


def model_resident(base_url, model):
    """Report whether Ollama already has this model loaded. None if unknown."""
    try:
        with urlopen(base_url.rstrip("/") + "/api/ps", timeout=5) as response:
            payload = json.load(response)
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            return None
        return any(isinstance(row, dict) and row.get("name") == model for row in models)
    except (OSError, ValueError, json.JSONDecodeError, AttributeError, TypeError):
        return None


def evaluate(dataset, store, scope):
    """Measure dense retrieval quality and latency against labeled memory/query pairs."""
    validate_dataset(dataset)
    rows = [
        (point_id(scope, "manual_tool", m["id"]), payload(m["text"], scope, "manual_tool"))
        for m in dataset["memories"]
    ]
    names = {point_id(scope, "manual_tool", m["id"]): m["id"] for m in dataset["memories"]}

    def set_phase(name):
        """Tag timed wrappers when this store is instrumented; ignore fakes."""
        for obj in (getattr(store, "embedder", None), getattr(store, "client", None)):
            if obj is not None and hasattr(obj, "phase"):
                obj.phase = name

    set_phase("upsert")
    upsert_started = time.monotonic()
    store.upsert(rows)
    upsert_ms = (time.monotonic() - upsert_started) * 1000
    set_phase("first_search")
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
    if latencies:
        timing["p99_ms"] = nearest_rank(latencies, 99)
        timing["max_ms"] = latencies[-1]
        # A clock that does not advance (seen on Windows for an instant fake
        # search) must not become an infinite throughput.
        elapsed_ms = sum(latencies)
        timing["throughput_per_s"] = len(latencies) / (elapsed_ms / 1000) if elapsed_ms else None
    else:
        timing["p99_ms"] = None
        timing["max_ms"] = None
        timing["throughput_per_s"] = None
    timing["failures"] = 0
    timing["timeouts"] = 0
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
        "search_latency_ms_p99": timing["p99_ms"],
        "search_latency_ms_max": timing["max_ms"],
        "upsert_wall_ms": upsert_ms,
        "upsert_docs": len(rows),
        "upsert_docs_per_s": (len(rows) / (upsert_ms / 1000)) if upsert_ms else None,
        "ranking_depth": max(METRIC_CUTOFFS),
        "production_top_k": PRODUCTION_TOP_K,
        "metric_cutoffs": list(METRIC_CUTOFFS),
        "latency_method": (
            "nearest-rank p50/p95/p99 over per-query first-pass search wall time; "
            "max is the largest sample; a raised error aborts the run instead of "
            "entering these denominators"
        ),
    }


def publish_json(path, text):
    """Replace a report only after the complete document is durable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(text if text.endswith("\n") else text + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def stage_block(calls, phase):
    """Summarize one phase and keep the raw samples for the evidence file."""
    selected = [call for call in calls if call["phase"] == phase]
    summary = series_summary(call["ms"] for call in selected)
    summary["samples_ms"] = [call["ms"] for call in selected]
    if selected and "texts" in selected[0]:
        summary["texts"] = [call["texts"] for call in selected]
        summary["texts_total"] = sum(call["texts"] for call in selected)
    return summary


def main(argv=None):
    """Run a UTF-8 dataset evaluation in a disposable store and print JSON."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "tests/fixtures/retrieval.json",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    validate_dataset(dataset)
    with tempfile.TemporaryDirectory(prefix="hermes-qdrant-evaluation-") as home:
        cfg = load_config(
            home, {"qdrant": {"mode": "embedded"}, "search": disposable_search_settings()}
        )
        pipeline = embedding_config(cfg)
        inner = build_embedder(None, cfg)
        embedder = TimedEmbedder(inner)
        client = TimedClient(build_client(cfg))
        store = QdrantStore(client, cfg, embedder)
        try:
            resident = model_resident(pipeline["base_url"], pipeline["model"])
            embedder.phase = client.phase = "initialize"
            started = time.monotonic()
            store.initialize()
            initialize_ms = (time.monotonic() - started) * 1000
            result = evaluate(
                dataset,
                store,
                Scope("evaluation", "hermes"),
            )
            embedder.phase = client.phase = "warm_repeat_search"
            repeat = []
            try:
                for query in dataset["queries"]:
                    started = time.monotonic()
                    store.search(
                        query["query"],
                        Scope("evaluation", "hermes"),
                        top_k=max(METRIC_CUTOFFS),
                    )
                    repeat.append((time.monotonic() - started) * 1000)
                warm_repeat = series_summary(repeat)
                warm_repeat["status"] = "complete"
            except Exception as exc:  # keep a completed first pass if the repeat fails
                warm_repeat = {
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "samples": len(repeat),
                }
            result.update(
                embedding={key: pipeline[key] for key in ("provider", "model", "dimensions")},
                embedding_base_url=pipeline["base_url"],
                embedding_fingerprint=embedder.fingerprint,
                model_resident_before_initialize=resident,
                initialize_wall_ms=initialize_ms,
                stages={
                    "initialize_document_embed": stage_block(embedder.document_calls, "initialize"),
                    "initialize_qdrant_upsert": stage_block(client.upsert_calls, "initialize"),
                    "upsert_document_embed": stage_block(embedder.document_calls, "upsert"),
                    "upsert_qdrant_upsert": stage_block(client.upsert_calls, "upsert"),
                    "first_search_query_embed": stage_block(embedder.query_calls, "first_search"),
                    "first_search_qdrant_query": stage_block(client.query_calls, "first_search"),
                    "warm_repeat_query_embed": stage_block(
                        embedder.query_calls, "warm_repeat_search"
                    ),
                    "warm_repeat_qdrant_query": stage_block(
                        client.query_calls, "warm_repeat_search"
                    ),
                },
                warm_repeat_search=warm_repeat,
                search_config={
                    "mode": cfg["qdrant"]["mode"],
                    "requested_top_k": max(METRIC_CUTOFFS),
                    "configured_top_k": cfg["search"]["top_k"],
                    "candidate_k": cfg["search"]["candidate_k"],
                    "hnsw_ef": cfg["search"]["hnsw_ef"],
                    "hnsw_ef_applied": cfg["qdrant"]["mode"] != "embedded",
                    "exact": cfg["search"]["exact"],
                    "min_score": cfg["search"]["min_score"],
                    "rerank": cfg["search"]["rerank"],
                },
                process_memory_kb=process_memory_kb(),
                qdrant_client_version=version("qdrant-client"),
                platform=platform.platform(),
                python=platform.python_version(),
                dataset=str(args.dataset.name),
                note=(
                    "Synthetic labeled retrieval cases; results are not a production recall "
                    "guarantee. Legacy mrr is MRR at production top_k. MRR@10 is mrr_at_10. "
                    "The search requests ten hits so K=10 is a real prefix of that ranking. "
                    "Embedded mode does not apply hnsw_ef. "
                    "model_resident_before_initialize is a snapshot of /api/ps taken "
                    "immediately before initialize. It is not a lock: another process can "
                    "load or unload the model before the probe runs. Treat a false value as "
                    "a cold load only when this process is the only Ollama client. "
                    "First-pass searches then run with the model loaded and a newly created "
                    "collection. warm_repeat_search repeats those queries on the same collection."
                ),
            )
            text = json.dumps(result, indent=2)
            if args.output:
                publish_json(args.output, text)
            print(text)
        finally:
            store.close()
            embedder.close()


if __name__ == "__main__":
    main()
