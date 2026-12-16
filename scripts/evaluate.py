"""Evaluate real embedding retrieval against a labeled synthetic pilot dataset."""

import argparse
import hashlib
import json
import math
import os
import platform
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_memory.config import embedding_config, load_config
from qdrant_memory.embedding import HTTPEmbeddingProvider, build_embedder
from qdrant_memory.models import Scope, normalize, payload, point_id
from qdrant_memory.percentiles import nearest_rank
from qdrant_memory.qdrant_store import QdrantStore, build_client
from qdrant_memory.quality_metrics import latency_summary

CUTOFFS = (1, 3, 5, 8, 10)
PRODUCTION_TOP_K = 8
PRODUCTION_CANDIDATE_K = 24
DIAGNOSTIC_TOP_K = 10
METRIC_SCHEMA_VERSION = 2
METRIC_FIELDS = tuple(
    f"{metric}_at_{k}"
    for k in CUTOFFS
    for metric in ("recall", "hit_rate", "precision", "mrr", "ndcg")
) + ("mrr",)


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
    """Score binary relevance at one cutoff."""
    top = retrieved[:k]
    dcg = sum(1 / math.log2(rank + 1) for rank, key in enumerate(top, 1) if key in relevant)
    ideal = sum(1 / math.log2(rank + 1) for rank in range(1, min(k, len(relevant)) + 1))
    return dcg / ideal if ideal else 0.0


def series_summary(values):
    """Summarize measured milliseconds with nearest-rank percentiles."""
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
    elapsed_ms = sum(ordered)
    return {
        "samples": len(ordered),
        "p50_ms": nearest_rank(ordered, 50),
        "p95_ms": nearest_rank(ordered, 95),
        "p99_ms": nearest_rank(ordered, 99),
        "max_ms": ordered[-1],
        "failures": 0,
        "timeouts": 0,
        "throughput_per_s": len(ordered) / (elapsed_ms / 1000) if elapsed_ms else None,
    }


class TimedEmbedder:
    """Time actual document and query embedding calls without changing vectors."""

    def __init__(self, inner):
        """Wrap one embedder without changing its identity or results."""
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
            {"phase": self.phase, "texts": len(texts), "ms": (time.monotonic() - started) * 1000}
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
    """Time Qdrant query and upsert round trips while preserving client behavior."""

    def __init__(self, inner):
        """Wrap one Qdrant client and retain its phase-specific timings."""
        self._inner = inner
        self.phase = "unspecified"
        self.query_calls = []
        self.upsert_calls = []

    @property
    def _client(self):
        """Keep local-engine detection on the inner client."""
        return getattr(self._inner, "_client", None)

    def __getattr__(self, name):
        """Forward every untimed client method."""
        return getattr(self._inner, name)

    def query_points(self, *args, **kwargs):
        """Time one Qdrant query call."""
        started = time.monotonic()
        result = self._inner.query_points(*args, **kwargs)
        self.query_calls.append({"phase": self.phase, "ms": (time.monotonic() - started) * 1000})
        return result

    def upsert(self, *args, **kwargs):
        """Time one Qdrant upsert call."""
        started = time.monotonic()
        result = self._inner.upsert(*args, **kwargs)
        self.upsert_calls.append({"phase": self.phase, "ms": (time.monotonic() - started) * 1000})
        return result

    def close(self):
        """Close the wrapped Qdrant client."""
        self._inner.close()


def stage_summary(calls, phase):
    """Summarize one phase and include its raw timing samples for rescoring."""
    selected = [call for call in calls if call["phase"] == phase]
    result = series_summary([call["ms"] for call in selected])
    result["samples_ms"] = [call["ms"] for call in selected]
    if selected and "texts" in selected[0]:
        result["texts"] = [call["texts"] for call in selected]
        result["texts_total"] = sum(call["texts"] for call in selected)
    return result


def process_memory_kb():
    """Read process RSS on Linux and peak RSS where the platform exposes it."""
    status = Path("/proc/self/status")
    values = {}
    if status.exists():
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                values["rss_kb"] = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                values["hwm_kb"] = int(line.split()[1])
    if values.get("hwm_kb") is None:
        try:
            import resource

            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            values["hwm_kb"] = int(peak / 1024) if sys.platform == "darwin" else int(peak)
        except (ImportError, OSError, ValueError):
            values["hwm_kb"] = None
    values.setdefault("rss_kb", None)
    return {"rss_kb": values.get("rss_kb"), "hwm_kb": values.get("hwm_kb")}


def ollama_residency(base_url, model):
    """Return selected loopback Ollama residency data for the requested model."""
    parsed = urlsplit(base_url)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return None
    try:
        with httpx2.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = client.get(base_url.rstrip("/") + "/api/ps")
            response.raise_for_status()
            payload_data = response.json()
        models = payload_data.get("models") if isinstance(payload_data, dict) else None
        if not isinstance(models, list):
            return None
        for row in models:
            if isinstance(row, dict) and row.get("name") == model:
                return {"loaded": True, "digest": row.get("digest")}
        return {"loaded": False, "digest": None}
    except (httpx2.HTTPError, ValueError, AttributeError, TypeError):
        return None


def model_resident(base_url, model):
    """Report whether Ollama has a model loaded; return null if status is unknown."""
    state = ollama_residency(base_url, model)
    return state["loaded"] if state is not None else None


def search_at_depths(store, scope, query, *, production_first, set_phase=None):
    """Time two independent requests, following the selected depth order."""
    order = (("production", PRODUCTION_TOP_K), ("diagnostic", DIAGNOSTIC_TOP_K))
    results = {}
    for name, depth in order if production_first else reversed(order):
        if set_phase is not None:
            set_phase(name)
        started = time.monotonic()
        hits = store.search(query, scope, top_k=depth)
        elapsed = (time.monotonic() - started) * 1000
        results[name] = hits, elapsed
    return results["production"], results["diagnostic"]


def _fsync_directory(directory):
    """Persist a rename on platforms that support directory descriptors."""
    flags = getattr(os, "O_DIRECTORY", 0) | os.O_RDONLY
    try:
        dir_fd = os.open(directory, flags)
    except OSError:
        # Windows and some sandboxed filesystems refuse directory descriptors.
        return
    try:
        try:
            os.fsync(dir_fd)
        except OSError:
            # Directory fsync is advisory; the atomic replace already succeeded.
            return
    finally:
        os.close(dir_fd)


def publish_json(path, text):
    """Publish one complete evidence file without silently clobbering another run.

    Concurrent evaluators targeting the same path fail instead of racing on
    ``os.replace``. A deliberate rerun must remove or rename the previous report
    first. After a successful replace, the parent directory is fsynced where the
    platform supports it so a crash cannot lose the directory update.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".publishing")
    try:
        lock_fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise FileExistsError(f"Another evaluation is already publishing {path}") from exc
    temporary = None
    try:
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite an existing evaluation report at {path}")
        handle = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        )
        temporary = Path(handle.name)
        with handle:
            handle.write(text if text.endswith("\n") else text + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(path.parent)
    except BaseException:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise
    finally:
        os.close(lock_fd)
        lock.unlink(missing_ok=True)


def evaluate(dataset, store, scope, *, candidate_depth=None):
    """Measure actual production-depth and separate diagnostic-depth retrieval."""
    validate_dataset(dataset)
    rows = [
        (point_id(scope, "manual_tool", m["id"]), payload(m["text"], scope, "manual_tool"))
        for m in dataset["memories"]
    ]
    names = {point_id(scope, "manual_tool", m["id"]): m["id"] for m in dataset["memories"]}
    if candidate_depth is None:
        cfg = getattr(store, "cfg", None)
        search_config = cfg.get("search", {}) if isinstance(cfg, dict) else {}
        candidate_depth = search_config.get("candidate_k")

    def set_phase(name):
        """Tag timed wrappers when the store is instrumented; ignore fakes."""
        for obj in (getattr(store, "embedder", None), getattr(store, "client", None)):
            if obj is not None and hasattr(obj, "phase"):
                obj.phase = name

    set_phase("upsert")
    upsert_started = time.monotonic()
    store.upsert(rows)
    upsert_ms = (time.monotonic() - upsert_started) * 1000
    samples, diagnostic_samples, abstentions = [], [], []
    production_latencies, diagnostic_latencies, comparison_cases = [], [], []
    multi_relevant_cases = []
    for index, query in enumerate(dataset["queries"], 1):
        (production_hits, production_ms), (diagnostic_hits, diagnostic_ms) = search_at_depths(
            store,
            scope,
            query["query"],
            production_first=index % 2 == 1,
            set_phase=lambda name: set_phase(f"first_search_{name}"),
        )
        production_latencies.append(production_ms)
        production_retrieved = ranked_memory_ids(production_hits, names)
        diagnostic_latencies.append(diagnostic_ms)
        diagnostic_retrieved = ranked_memory_ids(diagnostic_hits, names)
        diagnostic_prefix = diagnostic_retrieved[:PRODUCTION_TOP_K]
        comparison_cases.append(
            {
                "query_index": index,
                "category": query.get("category") or "uncategorized",
                "same_top_8": production_retrieved == diagnostic_prefix,
                "production_top_8": production_retrieved,
                "diagnostic_top_10_prefix_8": diagnostic_prefix,
                "diagnostic_ranks_9_10": diagnostic_retrieved[PRODUCTION_TOP_K:DIAGNOSTIC_TOP_K],
            }
        )
        relevant = set(query["relevant_ids"])
        if not relevant:
            # No memory answers this query. Record the top score so separability can be
            # studied, but never score it as a recall miss. No abstention threshold exists.
            abstentions.append(
                {
                    "category": query.get("category") or "abstention",
                    "top1_score": production_hits[0].score if production_hits else None,
                }
            )
            continue
        if len(relevant) > 1:
            matched_at_8 = relevant.intersection(production_retrieved)
            multi_relevant_cases.append(
                {
                    "query_index": index,
                    "expected": len(relevant),
                    "matched": len(matched_at_8),
                    "missing_ids": sorted(relevant - matched_at_8),
                }
            )
        production_sample = {"category": query.get("category") or "uncategorized"}
        for k in CUTOFFS[:-1]:
            matched = relevant.intersection(production_retrieved[:k])
            production_sample[f"recall_at_{k}"] = len(matched) / len(relevant)
            production_sample[f"hit_rate_at_{k}"] = int(bool(matched))
            # Historical denominator: min(K, corpus size), not always K.
            production_sample[f"precision_at_{k}"] = len(matched) / min(k, len(rows))
            production_sample[f"mrr_at_{k}"] = reciprocal_rank(production_retrieved[:k], relevant)
            production_sample[f"ndcg_at_{k}"] = binary_ndcg(production_retrieved, relevant, k)
        diagnostic_sample = {"category": production_sample["category"]}
        for k in CUTOFFS:
            matched = relevant.intersection(diagnostic_retrieved[:k])
            diagnostic_sample[f"recall_at_{k}"] = len(matched) / len(relevant)
            diagnostic_sample[f"hit_rate_at_{k}"] = int(bool(matched))
            diagnostic_sample[f"precision_at_{k}"] = len(matched) / min(k, len(rows))
            diagnostic_sample[f"mrr_at_{k}"] = reciprocal_rank(diagnostic_retrieved[:k], relevant)
            diagnostic_sample[f"ndcg_at_{k}"] = binary_ndcg(diagnostic_retrieved, relevant, k)
        # The ordinary evaluator's legacy headline remains MRR@10.
        diagnostic_sample["mrr"] = diagnostic_sample["mrr_at_10"]
        production_sample["mrr"] = diagnostic_sample["mrr"]
        samples.append(production_sample)
        diagnostic_samples.append(diagnostic_sample)

    def summarize(items, fields):
        """Summarize retrieval quality for the supplied labeled query samples."""
        return {
            "queries": len(items),
            **{
                metric: sum(item[metric] for item in items) / len(items) if items else None
                for metric in fields
            },
        }

    categories = sorted({sample["category"] for sample in samples})
    production_fields = tuple(
        f"{metric}_at_{k}"
        for k in CUTOFFS[:-1]
        for metric in ("recall", "hit_rate", "precision", "mrr", "ndcg")
    ) + ("mrr",)
    diagnostic_fields = METRIC_FIELDS
    production_summary = summarize(samples, production_fields)
    diagnostic_summary = summarize(diagnostic_samples, diagnostic_fields)
    production_metrics = {key: value for key, value in production_summary.items() if key != "mrr"}
    timing = series_summary(production_latencies)
    diagnostic_timing = series_summary(diagnostic_latencies)
    scores = sorted(item["top1_score"] for item in abstentions if item["top1_score"] is not None)
    score_summary = latency_summary(scores)

    return {
        "memories": len(rows),
        **production_summary,
        # Preserve the ordinary evaluator's legacy @10 fields from the explicit
        # diagnostic request. Production headline fields above use the top-8 request.
        **{
            f"{metric}_at_10": diagnostic_summary[f"{metric}_at_10"]
            for metric in ("recall", "hit_rate", "precision", "mrr", "ndcg")
        },
        "mrr_at_10": diagnostic_summary["mrr_at_10"],
        "mrr": diagnostic_summary["mrr"],
        "metric_schema_version": METRIC_SCHEMA_VERSION,
        "metric_cutoffs": list(CUTOFFS),
        "precision_denominator": "min(requested cutoff, corpus size)",
        "search_order": "production first on odd queries, diagnostic first on even queries",
        "production_metrics": production_metrics,
        "diagnostic_metrics": diagnostic_summary,
        "search_depth": {
            "production_default": PRODUCTION_TOP_K,
            "requested_production_depth": PRODUCTION_TOP_K,
            "diagnostic_depth": DIAGNOSTIC_TOP_K,
            "candidate_depth": candidate_depth,
            "legacy_mrr_semantics": "MRR@10",
        },
        "depth_comparison": {
            "compared_queries": len(comparison_cases),
            "same_top_8_count": sum(case["same_top_8"] for case in comparison_cases),
            "different_top_8_count": sum(not case["same_top_8"] for case in comparison_cases),
            "cases": comparison_cases,
        },
        "multi_relevant_production": {
            "queries": len(multi_relevant_cases),
            "hit_queries": sum(case["matched"] > 0 for case in multi_relevant_cases),
            "complete_queries": sum(not case["missing_ids"] for case in multi_relevant_cases),
            "mean_recall_at_8": (
                sum(case["matched"] / case["expected"] for case in multi_relevant_cases)
                / len(multi_relevant_cases)
                if multi_relevant_cases
                else None
            ),
            "cases": multi_relevant_cases,
        },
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
            category: summarize(
                [sample for sample in samples if sample["category"] == category], production_fields
            )
            for category in categories
        },
        **timing,
        "search_latency_ms_p50": timing["p50_ms"],
        "search_latency_ms_p95": timing["p95_ms"],
        "search_latency_ms_p99": timing["p99_ms"],
        "search_latency_ms_max": timing["max_ms"],
        "diagnostic_search_latency": diagnostic_timing,
        "diagnostic_search_latency_ms_p50": diagnostic_timing["p50_ms"],
        "diagnostic_search_latency_ms_p95": diagnostic_timing["p95_ms"],
        "diagnostic_search_latency_ms_p99": diagnostic_timing["p99_ms"],
        "diagnostic_search_latency_ms_max": diagnostic_timing["max_ms"],
        "upsert_wall_ms": upsert_ms,
        "upsert_docs": len(rows),
        "upsert_docs_per_s": len(rows) / (upsert_ms / 1000) if upsert_ms else None,
        "latency_method": (
            "Nearest-rank percentiles over independent top_k=8 production and top_k=10 "
            "diagnostic calls; errors abort rather than enter denominators."
        ),
    }


def anonymous_loopback_url(value):
    """Accept only a numeric HTTP loopback origin with an explicit port."""
    error = argparse.ArgumentTypeError("expected an anonymous loopback HTTP origin with a port")
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise error from exc
    if (
        url.scheme != "http"
        or not port
        or url.netloc not in {f"127.0.0.1:{port}", f"[::1]:{port}"}
        or url.path not in {"", "/"}
        or "?" in value
        or "#" in value
    ):
        raise error
    return value.rstrip("/")


def evaluation_embedding(home, endpoint):
    """Open the configured default or an anonymous isolated embedding connection."""
    cfg = load_config(
        home,
        {
            "qdrant": {"mode": "embedded"},
            "search": {"top_k": PRODUCTION_TOP_K, "candidate_k": PRODUCTION_CANDIDATE_K},
            **({"embedding": {"base_url": endpoint}} if endpoint else {}),
        },
        resolve_secrets=endpoint is None,
        json_reader=(lambda _path: {}) if endpoint else None,
    )
    if endpoint is None:
        return cfg, build_embedder(None, cfg)
    pipeline = embedding_config(cfg)
    client = httpx2.Client(
        timeout=pipeline["timeout_seconds"], trust_env=False, follow_redirects=False
    )
    return cfg, HTTPEmbeddingProvider(pipeline, client=client, secret_reader=lambda _name: None)


def main(argv=None):
    """Run a UTF-8 dataset evaluation in a disposable store and print JSON."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "tests/fixtures/retrieval.json",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--embedding-url", type=anonymous_loopback_url, help="Anonymous local Ollama origin"
    )
    args = parser.parse_args(argv)
    dataset_bytes = args.dataset.read_bytes()
    dataset = json.loads(dataset_bytes.decode("utf-8"))
    validate_dataset(dataset)
    with tempfile.TemporaryDirectory(prefix="hermes-qdrant-evaluation-") as home:
        cfg, inner = evaluation_embedding(home, args.embedding_url)
        pipeline = embedding_config(cfg)
        embedder = TimedEmbedder(inner)
        client = TimedClient(build_client(cfg))
        store = QdrantStore(client, cfg, embedder)
        try:
            resident = model_resident(pipeline["base_url"], pipeline["model"])
            memory_before_initialize = process_memory_kb()
            embedder.phase = client.phase = "initialize"
            initialize_started = time.monotonic()
            store.initialize()
            initialize_ms = (time.monotonic() - initialize_started) * 1000
            result = evaluate(
                dataset,
                store,
                Scope("evaluation", "hermes"),
                candidate_depth=cfg["search"]["candidate_k"],
            )
            warm_production, warm_diagnostic = [], []
            warm_repeat = {"status": "complete"}
            try:
                repeats = (
                    ("production", PRODUCTION_TOP_K, warm_production),
                    ("diagnostic", DIAGNOSTIC_TOP_K, warm_diagnostic),
                )
                for index, query in enumerate(dataset["queries"], 1):
                    for name, depth, times in repeats if index % 2 == 0 else reversed(repeats):
                        embedder.phase = client.phase = f"warm_repeat_{name}"
                        started = time.monotonic()
                        store.search(query["query"], Scope("evaluation", "hermes"), top_k=depth)
                        times.append((time.monotonic() - started) * 1000)
            except Exception as exc:  # retain the completed first pass if a repeat fails
                warm_repeat = {
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "production_samples": len(warm_production),
                    "diagnostic_samples": len(warm_diagnostic),
                }
            else:
                warm_repeat.update(
                    production_top_k_8=series_summary(warm_production),
                    diagnostic_top_k_10=series_summary(warm_diagnostic),
                )
            memory_after_repeats = process_memory_kb()
            memory_growth = None
            before_peak = memory_before_initialize.get("hwm_kb")
            after_peak = memory_after_repeats.get("hwm_kb")
            if before_peak is not None and after_peak is not None:
                memory_growth = max(0, after_peak - before_peak)
            endpoint_host = urlsplit(pipeline["base_url"]).hostname
            result.update(
                embedding={key: pipeline[key] for key in ("provider", "model", "dimensions")},
                embedding_endpoint_scope=(
                    "loopback"
                    if endpoint_host in {"127.0.0.1", "localhost", "::1"}
                    else "non_loopback"
                ),
                embedding_fingerprint=embedder.fingerprint,
                model_resident_before_initialize=resident,
                ollama_residency_after_repeats=ollama_residency(
                    pipeline["base_url"], pipeline["model"]
                ),
                dataset_sha256=hashlib.sha256(dataset_bytes).hexdigest(),
                initialize_wall_ms=initialize_ms,
                stages={
                    "initialize_document_embed": stage_summary(
                        embedder.document_calls, "initialize"
                    ),
                    "initialize_qdrant_upsert": stage_summary(client.upsert_calls, "initialize"),
                    "upsert_document_embed": stage_summary(embedder.document_calls, "upsert"),
                    "upsert_qdrant_upsert": stage_summary(client.upsert_calls, "upsert"),
                    "first_search_production_query_embed": stage_summary(
                        embedder.query_calls, "first_search_production"
                    ),
                    "first_search_production_qdrant_query": stage_summary(
                        client.query_calls, "first_search_production"
                    ),
                    "first_search_diagnostic_query_embed": stage_summary(
                        embedder.query_calls, "first_search_diagnostic"
                    ),
                    "first_search_diagnostic_qdrant_query": stage_summary(
                        client.query_calls, "first_search_diagnostic"
                    ),
                    "warm_repeat_production_query_embed": stage_summary(
                        embedder.query_calls, "warm_repeat_production"
                    ),
                    "warm_repeat_production_qdrant_query": stage_summary(
                        client.query_calls, "warm_repeat_production"
                    ),
                    "warm_repeat_diagnostic_query_embed": stage_summary(
                        embedder.query_calls, "warm_repeat_diagnostic"
                    ),
                    "warm_repeat_diagnostic_qdrant_query": stage_summary(
                        client.query_calls, "warm_repeat_diagnostic"
                    ),
                },
                warm_repeat_search=warm_repeat,
                search_config={
                    "mode": cfg["qdrant"]["mode"],
                    "requested_production_top_k": PRODUCTION_TOP_K,
                    "requested_diagnostic_top_k": DIAGNOSTIC_TOP_K,
                    "configured_top_k": cfg["search"]["top_k"],
                    "candidate_k": cfg["search"]["candidate_k"],
                    "hnsw_ef": cfg["search"]["hnsw_ef"],
                    "hnsw_ef_applied": cfg["qdrant"]["mode"] != "embedded",
                    "exact": cfg["search"]["exact"],
                    "min_score": cfg["search"]["min_score"],
                    "rerank": cfg["search"]["rerank"],
                },
                process_memory_kb=memory_after_repeats,
                process_peak_rss_growth_kb=memory_growth,
                qdrant_client_version=version("qdrant-client"),
                platform=platform.platform(),
                python=platform.python_version(),
                dataset=str(args.dataset.name),
                note=(
                    "Synthetic labeled retrieval cases; results are not a production recall "
                    "guarantee. Production metrics use an explicit top_k=8 request; diagnostic "
                    "depth-10 metrics use a separate request. The per-query depth comparison "
                    "records whether the returned top-8 prefixes differ. Embedded mode does "
                    "not apply hnsw_ef. Model residency is sampled before initialize and is "
                    "not a lock against other Ollama clients."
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
