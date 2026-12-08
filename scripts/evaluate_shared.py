"""Reproduce private/shared latency and labeled quality on disposable real Qdrant."""

import argparse
import hashlib
import json
import os
import platform
import queue
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_memory.config import DEFAULTS
from qdrant_memory.quality_metrics import latency_summary
from qdrant_memory.shared_client import call
from qdrant_memory.shared_service import SharedOwner, load_policy
from qdrant_memory.standalone import call_tool, open_runtime
from scripts.evaluate import (
    CUTOFFS,
    DIAGNOSTIC_TOP_K,
    METRIC_SCHEMA_VERSION,
    PRODUCTION_CANDIDATE_K,
    PRODUCTION_TOP_K,
    binary_ndcg,
    ollama_residency,
    reciprocal_rank,
    validate_dataset,
    validate_ids,
)


def quality(rows, relevant, k=5, *, top_k=DIAGNOSTIC_TOP_K):
    """Score distinct ranked identities at the fixed shared-evaluation cutoff."""
    if type(k) is not int or k != 5:
        raise ValueError("Shared retrieval metrics require cutoff k=5")
    if not isinstance(relevant, (set, frozenset, list, tuple)) or not relevant:
        raise ValueError("Shared retrieval metrics require nonempty relevance labels")
    relevant = validate_ids(list(relevant), "Relevance labels")
    if not isinstance(rows, (list, tuple)) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Search results must be a sequence of objects with IDs")
    retrieved = [row.get("id") for row in rows]
    validate_ids(retrieved, "Search results")
    scores = {}
    for cutoff in (cutoff for cutoff in CUTOFFS if cutoff <= top_k):
        top = retrieved[:cutoff]
        count = len(relevant.intersection(top))
        scores[f"recall_at_{cutoff}"] = count / len(relevant)
        scores[f"hit_rate_at_{cutoff}"] = int(bool(count))
        # Shared Evaluation has historically divided by the requested cutoff.
        scores[f"precision_at_{cutoff}"] = count / cutoff
        scores[f"mrr_at_{cutoff}"] = reciprocal_rank(top, relevant)
        scores[f"ndcg_at_{cutoff}"] = binary_ndcg(retrieved, relevant, cutoff)
    # Historical unqualified MRR is over the complete returned depth-10 ranking.
    if top_k == DIAGNOSTIC_TOP_K:
        scores["mrr"] = reciprocal_rank(retrieved, relevant)
    return scores


def timings(samples):
    """Report reproducible sample counts and milliseconds without hiding overhead."""
    values = sorted(samples)
    summary = latency_summary(values)
    return {**summary, "max_ms": values[-1] if values else None}


def checked(result):
    """Never report a failed operation as a successful benchmark sample."""
    if "error" in result:
        raise RuntimeError(result["error"]["type"])
    return result


def _diagnostics(stream):
    """Return the bounded stderr tail of a failed helper process."""
    stream.seek(0)
    text = stream.read().strip()
    return text[-1500:] if text else "(no diagnostics)"


@contextmanager
def service(home, policy):
    """Measure readiness including process startup, validation and durable recovery."""
    started = time.perf_counter()
    # Diagnostics go to an unnamed file: the child can never stall on a full
    # stderr pipe, and a failed startup stays explainable.
    diagnostics = tempfile.TemporaryFile(mode="w+t")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "qdrant_memory.standalone",
            "--home",
            str(home),
            "shared-serve",
            "--policy",
            str(policy),
            "--port",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=diagnostics,
        text=True,
        cwd=Path(policy).parent,
        start_new_session=os.name != "nt",
    )
    assert process.stdout is not None
    try:
        lines = queue.Queue()
        threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
        try:
            line = lines.get(timeout=120)
        except queue.Empty:
            raise TimeoutError(
                "Shared service did not become ready: " + _diagnostics(diagnostics)
            ) from None
        if not line:
            raise RuntimeError(
                "Shared service exited before readiness: " + _diagnostics(diagnostics)
            )
        ready = json.loads(line)
        if not ready.get("ready"):
            raise RuntimeError("Shared service startup failed: " + _diagnostics(diagnostics))
        startup_ms = (time.perf_counter() - started) * 1000
        rss = None
        if os.name != "nt":
            rss = int(
                subprocess.check_output(
                    ["ps", "-o", "rss=", "-p", str(process.pid)], text=True
                ).strip()
            )
        yield ready["url"], startup_ms, rss
    finally:
        if process.poll() is None:
            try:
                process.send_signal(signal.SIGINT if os.name != "nt" else signal.SIGTERM)
            except ProcessLookupError:
                pass  # The service exited between the poll and the signal.
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()
        diagnostics.close()


def run(args):
    """Use the same labeled corpus/pipeline for both modes; never open user profiles."""
    dataset_bytes = args.dataset.read_bytes()
    dataset = json.loads(dataset_bytes.decode("utf-8"))
    validate_dataset(dataset, permit_abstention=False)
    token = uuid.uuid4().hex + uuid.uuid4().hex
    other = uuid.uuid4().hex + uuid.uuid4().hex
    reader_token = uuid.uuid4().hex + uuid.uuid4().hex
    collections = []
    with tempfile.TemporaryDirectory(prefix="qdrant-shared-evaluation-") as directory:
        root = Path(directory).resolve()
        policy = root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "clients": [
                        {
                            "token_sha256": hashlib.sha256(credential.encode()).hexdigest(),
                            "principal": principal,
                            "owner_id": owner,
                            "space_id": "evaluation",
                            "visibility": "shared",
                            "permission": "write",
                        }
                        for credential, principal, owner in [
                            (token, "reader-writer", "evaluation"),
                            (other, "foreign", "foreign"),
                            (reader_token, "second-agent", "evaluation"),
                        ]
                    ]
                }
            )
        )
        policy.chmod(0o600)
        result = {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "model": args.model,
            "dimensions": args.dimensions,
            "dataset": args.dataset.name,
            "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
            "backend": "server" if args.qdrant_url else "embedded",
            "metric_schema_version": METRIC_SCHEMA_VERSION,
            "profiles": {},
        }
        production = {"top_k": PRODUCTION_TOP_K, "candidate_k": PRODUCTION_CANDIDATE_K}
        diagnostic = {"top_k": DIAGNOSTIC_TOP_K, "candidate_k": max(24, len(dataset["memories"]))}
        lanes = {
            "production": (production, ("private", "shared")),
            "diagnostic": (diagnostic, ("shared", "private")),
        }
        selection = getattr(args, "profile", "both")
        schedule = [
            (profile, mode)
            for profile, (_, modes) in lanes.items()
            if selection in ("both", profile)
            for mode in modes
        ]
        result["lane_order"] = [list(lane) for lane in schedule]
        max_depth = PRODUCTION_TOP_K if selection == "production" else DIAGNOSTIC_TOP_K
        result["metric_cutoffs"] = [cutoff for cutoff in CUTOFFS if cutoff <= max_depth]
        try:
            for profile, mode in schedule:
                search, _ = lanes[profile]
                profile_result = result["profiles"].setdefault(
                    profile,
                    {
                        "search_config": {**DEFAULTS["search"], **search},
                        "metric_cutoffs": [k for k in CUTOFFS if k <= search["top_k"]],
                        "precision_denominator": "requested cutoff",
                        "modes": {},
                    },
                )
                home = root / f"{profile}-{mode}"
                home.mkdir()
                qdrant = {"collection": "shared_eval_" + uuid.uuid4().hex}
                if args.qdrant_url:
                    qdrant.update(mode="server", url=args.qdrant_url)
                    collections.append(qdrant["collection"])
                cfg = {
                    "scope": {"user_id": "evaluation", "agent_id": "evaluation"},
                    "qdrant": qdrant,
                    "embedding": {
                        "model": args.model,
                        "dimensions": args.dimensions,
                        "base_url": args.embedding_url,
                        "timeout_seconds": 120,
                    },
                    "search": search,
                }
                (home / "qdrant-memory.json").write_text(json.dumps(cfg))
                residency_before = ollama_residency(args.embedding_url, args.model)
                init_started = time.perf_counter()
                with tempfile.TemporaryFile(mode="w+t") as init_diagnostics:
                    try:
                        completed = subprocess.run(
                            [
                                sys.executable,
                                "-m",
                                "qdrant_memory.standalone",
                                "--home",
                                str(home),
                                "init",
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=init_diagnostics,
                            timeout=180,
                        )
                    except subprocess.TimeoutExpired:
                        raise RuntimeError(
                            "Shared owner initialization timed out: "
                            + _diagnostics(init_diagnostics)
                        ) from None
                    if completed.returncode != 0:
                        raise RuntimeError(
                            "Shared owner initialization failed: " + _diagnostics(init_diagnostics)
                        )
                initialize_ms = (time.perf_counter() - init_started) * 1000
                if mode == "private":
                    with open_runtime(home) as runtime:

                        def private_invoke(name, data):
                            """Call the existing scoped tools on the open private Runtime."""
                            return call_tool(runtime, name, data)

                        profile_result["embedding_fingerprint"] = runtime.store.embedder.fingerprint
                        measured = measure(dataset, private_invoke, False, top_k=search["top_k"])
                        measured.update(
                            repeat_load(
                                private_invoke, dataset["queries"][0]["query"], args.repeats
                            )
                        )
                else:
                    with service(home, policy) as (url, startup_ms, rss):

                        def invoke(name, data):
                            """Use a separate authenticated agent for every retrieval."""
                            credential = reader_token if name.endswith("search") else token
                            return checked(call(url, credential, name, data))

                        checked(
                            call(
                                url,
                                other,
                                "qdrant_memory_add",
                                {
                                    "text": "foreign private synthetic sentinel",
                                    "request_id": "sentinel",
                                },
                            )
                        )
                        measured = measure(dataset, invoke, True, top_k=search["top_k"])
                        measured.update(startup_ms=startup_ms, owner_ready_rss_kib=rss)
                        # Scope check uses text, not relevance labels; every returned row must be authorized.
                        measured["scope_leakage_count"] = sum(
                            row["user_id"] != "evaluation"
                            for query in dataset["queries"]
                            for row in invoke("qdrant_memory_search", {"query": query["query"]})[
                                "memories"
                            ]
                        )
                        measured.update(
                            repeat_load(invoke, dataset["queries"][0]["query"], args.repeats)
                        )
                    with service(home, policy) as (_, recovery_ms, _):
                        measured["restart_ready_ms_no_pending_backlog"] = recovery_ms
                    # Test-only interruption after durable plan admission, before any Qdrant call.
                    # Independent-process kill correctness is covered by the acceptance suite.
                    with open_runtime(home, shared_owner=True) as runtime:
                        owner = SharedOwner(runtime, load_policy(policy))

                        def interrupted(*_):
                            """Leave exactly one synthetic durable request for timed restart."""
                            raise InterruptedError("Synthetic benchmark interruption")

                        owner._apply = interrupted
                        try:
                            owner.call(
                                token,
                                "qdrant_memory_add",
                                {
                                    "text": "Recovery performance probe",
                                    "request_id": "recovery-probe",
                                },
                            )
                        except InterruptedError:
                            pass
                    with service(home, policy) as (url, recovery_ms, _):
                        restored = checked(
                            call(
                                url,
                                reader_token,
                                "qdrant_memory_search",
                                {"query": "Recovery performance probe"},
                            )
                        )
                        if not any(
                            row["text"] == "Recovery performance probe"
                            for row in restored["memories"]
                        ):
                            raise RuntimeError("Prepared request was not recovered")
                        measured["restart_ready_ms_one_pending_request"] = recovery_ms
                measured["initialize_ms"] = initialize_ms
                measured["ollama_residency_before_initialize"] = residency_before
                measured["ollama_residency_after_lane"] = ollama_residency(
                    args.embedding_url, args.model
                )
                profile_result["modes"][mode] = measured
            # Preserve the published diagnostic report keys for existing readers.
            if historical := result["profiles"].get("diagnostic"):
                result["modes"] = historical["modes"]
                result["embedding_fingerprint"] = historical["embedding_fingerprint"]
                result["search_depth"] = {
                    "production_default": PRODUCTION_TOP_K,
                    "requested_shared_depth": diagnostic["top_k"],
                    "candidate_depth": diagnostic["candidate_k"],
                    "legacy_mrr_semantics": "MRR over the full returned depth-10 ranking",
                    "legacy_precision_at_5_denominator": 5,
                }
            result["limitations"] = [
                "Synthetic pilot corpus, one local machine; not production performance or recall claims.",
                "Private mode calls an open Runtime; shared mode includes a fresh HTTP client and local hop per call.",
                "Four-reader latency includes Runtime serialization and local embedding contention.",
                "Restart times include Python startup and collection/embedding validation; one pending plan is measured separately.",
                "RSS is owner process only, excluding Ollama/Qdrant server, OS caches and children.",
                "Host application UIs and Cloud authentication are not benchmarked.",
            ]
            if "production" in result["profiles"] and "diagnostic" in result["profiles"]:
                result["ranking_comparisons"] = ranking_comparisons(result["profiles"])
            return result
        finally:
            if args.qdrant_url:
                from qdrant_client import QdrantClient

                with closing(QdrantClient(url=args.qdrant_url)) as client:
                    for collection in collections:
                        if client.collection_exists(collection):
                            client.delete_collection(collection)


def repeat_load(invoke, query, repeats):
    """Compare identical repeated queries under one and four readers in both modes."""

    def repeated(_):
        """Measure the full caller-visible search including lock queue wait."""
        began = time.perf_counter()
        checked(invoke("qdrant_memory_search", {"query": query}))
        return (time.perf_counter() - began) * 1000

    result = {}
    for readers, label in ((1, "repeated_single_reader"), (4, "four_readers")):
        began = time.perf_counter()
        if readers == 1:
            samples = [repeated(i) for i in range(repeats)]
        else:
            with ThreadPoolExecutor(max_workers=readers) as pool:
                samples = list(pool.map(repeated, range(repeats)))
        result[label] = {
            **timings(samples),
            "requests_per_second": repeats / (time.perf_counter() - began),
        }
    return result


def measure(dataset, invoke, shared, *, top_k=DIAGNOSTIC_TOP_K):
    """Measure durable writes and cross-agent-equivalent retrieval against labels."""
    validate_dataset(dataset, permit_abstention=False)
    identifiers, writes, searches, samples, rankings = {}, [], [], [], []
    for i, memory in enumerate(dataset["memories"]):
        data = {"text": memory["text"]}
        if shared:
            data["request_id"] = f"save-{i}"
        began = time.perf_counter()
        saved = checked(invoke("qdrant_memory_add", data))
        writes.append((time.perf_counter() - began) * 1000)
        identifiers[memory["id"]] = saved["id"]
    corpus_ids = validate_ids(list(identifiers.values()), "Saved memory IDs")
    for index, query in enumerate(dataset["queries"], 1):
        began = time.perf_counter()
        rows = checked(invoke("qdrant_memory_search", {"query": query["query"]}))["memories"]
        searches.append((time.perf_counter() - began) * 1000)
        if isinstance(rows, (list, tuple)) and len(rows) > top_k:
            raise ValueError("Search returned more records than requested")
        scores = quality(rows, {identifiers[key] for key in query["relevant_ids"]}, top_k=top_k)
        if any(row["id"] not in corpus_ids for row in rows):
            raise ValueError("Search returned an identity outside the evaluation corpus")
        retrieved_ids = [row["id"] for row in rows]
        samples.append(scores)
        rankings.append(
            {
                "query_index": index,
                "query": query["query"],
                "retrieved_ids": retrieved_ids,
                "top_8": retrieved_ids[:PRODUCTION_TOP_K],
            }
        )
    return {
        "writes": timings(writes),
        "write_records_per_second": len(writes) / (sum(writes) / 1000),
        "searches": timings(searches),
        "first_search_ms": searches[0],
        "subsequent_searches": timings(searches[1:]),
        "quality": {key: statistics.mean(row[key] for row in samples) for key in samples[0]},
        "query_rankings": rankings,
    }


def ranking_comparisons(profiles):
    """Compare production and diagnostic top-eight IDs for every Shared Evaluation transport."""
    production = profiles.get("production", {}).get("modes", {})
    diagnostic = profiles.get("diagnostic", {}).get("modes", {})
    comparisons = {}
    for mode in sorted(set(production) & set(diagnostic)):
        left = production[mode].get("query_rankings") or []
        right = diagnostic[mode].get("query_rankings") or []
        if len(left) != len(right):
            raise ValueError("Shared Evaluation ranking lengths differ across profiles")
        cases = []
        for production_row, diagnostic_row in zip(left, right, strict=True):
            production_top = list(production_row["top_8"])
            diagnostic_top = list(diagnostic_row["top_8"])
            cases.append(
                {
                    "query_index": production_row["query_index"],
                    "query": production_row["query"],
                    "production_top_8": production_top,
                    "diagnostic_top_8": diagnostic_top,
                    "same_top_8": production_top == diagnostic_top,
                }
            )
        comparisons[mode] = {
            "different_top_8_count": sum(not case["same_top_8"] for case in cases),
            "cases": cases,
        }
    return comparisons


def main():
    """Print JSON evidence without credentials or memory contents."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "tests/fixtures/retrieval.json",
    )
    parser.add_argument("--model", default="qwen3-embedding:0.6b")
    parser.add_argument("--dimensions", type=int, default=1024)
    parser.add_argument("--embedding-url", default="http://127.0.0.1:11434")
    parser.add_argument("--qdrant-url")
    parser.add_argument("--repeats", type=int, default=24)
    parser.add_argument("--profile", choices=("both", "production", "diagnostic"), default="both")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    print(json.dumps(run(args), indent=2))


if __name__ == "__main__":
    main()
