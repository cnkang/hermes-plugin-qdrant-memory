"""Reusable interpreter benchmark and qualification runner.

The parent process launches the requested interpreter in an isolated temporary
working directory, measures cold startup/import/CLI paths and runs deterministic
synthetic workloads inside that interpreter. Raw samples, dependency
fingerprints, interpreter build flags, dataset hash and summary statistics are
written as JSON for later comparison across Python versions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import resource
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DATASET_VERSION = "synthetic-multilingual-memories-v1"
DEFAULT_SEED = 42
DEFAULT_MEMORIES = 500
DEFAULT_QUERIES = 16
DEFAULT_RUNS = 5

_TEXTS = (
    "Prefers concise status updates with exact command output.",
    "用户偏好中文回复，并在表格中展示精确版本号。",
    "Отдаёт предпочтение локальному хранилищу памяти.",
    "Dislikes duplicate reminders and stale project notes.",
    "日本語のステータス要約を好みます。",
    "Emoji marker 🚀 must survive UTF-8 import and export.",
    "Café résumé naïve coöperate — combining characters preserved.",
    "Prefers explicit error context over generic failure messages.",
)


def _digest(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def synthetic_memories(size: int, seed: int) -> list[dict[str, object]]:
    """Build deterministic multilingual synthetic memory records.

    No personal memory or provider data is read. Every record is derived from
    the seed and fixed text corpus so the dataset hash is reproducible.
    """
    rng = random.Random(seed)
    languages = ("en", "zh-CN", "zh-TW", "ru", "ja", "emoji", "latin-mixed", "en")
    records: list[dict[str, object]] = []
    for index in range(size):
        text = _TEXTS[index % len(_TEXTS)]
        records.append(
            {
                "id": f"mem-{index:06d}",
                "text": f"{text} #{index}",
                "scope": {
                    "user_id": f"bench-user-{index % 7}",
                    "agent_id": f"bench-agent-{index % 3}" if index % 2 else None,
                },
                "tags": [languages[index % len(languages)], f"bucket-{index % 11}"],
                "seq": index,
                "score_hint": round(rng.random(), 6),
                "updated_at": f"2026-01-{(index % 28) + 1:02d}T00:00:00Z",
            }
        )
    return records


def _vector_for(index: int, dimensions: int = 8) -> list[float]:
    digest = hashlib.sha256(f"vector-{index}".encode()).digest()
    return [((digest[i] / 255.0) * 2.0) - 1.0 for i in range(dimensions)]


def _normalize(text: str) -> str:
    return " ".join(text.casefold().replace("_", " ").replace("-", " ").split())


def _cpu_workload(records: list[dict[str, object]]) -> tuple[dict[str, float], int]:
    started = time.perf_counter()
    encoded = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    json_encode = time.perf_counter() - started

    started = time.perf_counter()
    decoded = json.loads(encoded.decode("utf-8"))
    json_decode = time.perf_counter() - started

    started = time.perf_counter()
    vocabulary: set[str] = set()
    totals = [0, 0, 0]
    for record in decoded:
        for token in _normalize(str(record["text"])).split():
            vocabulary.add(token)
            if any("\u4e00" <= char <= "\u9fff" for char in token):
                totals[0] += 1
            else:
                totals[1] += len(token)
        totals[2] += len(record["tags"])
    text_scan = time.perf_counter() - started
    expected = {"records": len(records), "tokens": len(vocabulary), "bytes": len(encoded)}
    assert expected["records"] == len(records) and totals[2] >= len(records)
    return {
        "json_encode_seconds": json_encode,
        "json_decode_seconds": json_decode,
        "text_scan_seconds": text_scan,
    }, len(vocabulary)


def _qdrant_workload(
    records: list[dict[str, object]], queries: int
) -> tuple[dict[str, float], dict[str, int]]:
    from qdrant_client import QdrantClient, models

    client = QdrantClient(":memory:")
    collection = "interpreter-benchmark"
    started = time.perf_counter()
    client.create_collection(
        collection,
        vectors_config=models.VectorParams(size=8, distance=models.Distance.COSINE),
    )
    points = [
        models.PointStruct(
            id=index,
            vector=_vector_for(index),
            payload={"text": record["text"], "tags": record["tags"]},
        )
        for index, record in enumerate(records)
    ]
    client.upsert(collection_name=collection, points=points, wait=True)
    upsert = time.perf_counter() - started

    started = time.perf_counter()
    hits = 0
    for query in range(queries):
        response = client.query_points(
            collection_name=collection,
            query=_vector_for(query),
            limit=5,
            with_payload=False,
        )
        hits += len(response.points)
    query_time = time.perf_counter() - started
    client.close()
    assert hits == queries * min(5, len(records))
    return {"qdrant_upsert_seconds": upsert, "qdrant_query_seconds": query_time}, {
        "points": len(points),
        "queries": queries,
        "hits": hits,
    }


def _child(workload: str, memories: int, queries: int, seed: int) -> int:
    """Run one deterministic workload in the selected interpreter and print JSON."""
    records = synthetic_memories(memories, seed)
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    timings: dict[str, float] = {}
    details: dict[str, object] = {}
    started = time.perf_counter()
    if workload in {"cpu", "all"}:
        cpu, vocabulary = _cpu_workload(records)
        timings.update(cpu)
        details["vocabulary"] = vocabulary
    if workload in {"qdrant", "all"}:
        qdrant, qdrant_details = _qdrant_workload(records, queries)
        timings.update(qdrant)
        details["qdrant"] = qdrant_details
    timings["workload_seconds"] = time.perf_counter() - started
    rss_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    unit = 1024 * 1024 if sys.platform == "darwin" else 1024
    payload = {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": sys.platform,
        "machine": platform.machine(),
        "threads": threading.active_count(),
        "gil_disabled": bool(getattr(sys, "_is_gil_enabled", lambda: True)() is False),
        "jit_available": bool(getattr(getattr(sys, "_jit", None), "is_available", lambda: False)()),
        "jit_enabled": bool(getattr(getattr(sys, "_jit", None), "is_enabled", lambda: False)()),
        "rss_before_mib": round(rss_before / unit, 2),
        "rss_after_mib": round(rss_after / unit, 2),
        "timings": {key: round(value, 6) for key, value in timings.items()},
        "details": details,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _run_timed(command: list[str], cwd: str, repeats: int) -> list[float]:
    samples: list[float] = []
    for _ in range(repeats):
        started = time.perf_counter()
        result = subprocess.run(
            command,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=180,
        )
        elapsed = time.perf_counter() - started
        if result.returncode != 0:
            raise RuntimeError(
                f"command failed ({result.returncode}): {' '.join(command)}\n{result.stderr[-2000:]}"
            )
        samples.append(round(elapsed, 6))
    return samples


def _summary(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    if len(ordered) == 1:
        p95 = ordered[0]
    else:
        index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
        p95 = ordered[index]
    return {
        "median": round(statistics.median(samples), 6),
        "p95": round(p95, 6),
        "min": round(min(samples), 6),
        "max": round(max(samples), 6),
    }


def run_benchmark(
    python: str, runs: int, memories: int, queries: int, seed: int
) -> dict[str, object]:
    """Collect startup and workload samples from one interpreter."""
    script_path = str(Path(__file__).resolve())
    if ("/" in python or os.sep in python) and not os.path.isabs(python):
        python = os.path.abspath(python)
    with tempfile.TemporaryDirectory(prefix="qdrant-interpreter-benchmark-") as workdir:
        startup = {
            "interpreter_baseline_seconds": _run_timed([python, "-c", "pass"], workdir, runs),
            "core_import_seconds": _run_timed(
                [python, "-c", "import qdrant_memory"], workdir, runs
            ),
            "cli_help_seconds": _run_timed(
                [python, "-m", "qdrant_memory.standalone", "--help"], workdir, runs
            ),
        }
        child_samples: list[dict[str, Any]] = []
        for _ in range(runs):
            command = [
                python,
                script_path,
                "--child",
                "all",
                "--memories",
                str(memories),
                "--queries",
                str(queries),
                "--seed",
                str(seed),
            ]
            result = subprocess.run(
                command, cwd=workdir, capture_output=True, text=True, timeout=180
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"workload failed for {python} ({result.returncode})\n{result.stderr[-3000:]}"
                )
            child_samples.append(json.loads(result.stdout))
        workload_keys = sorted(child_samples[0]["timings"])
        workload = {
            key: {
                "samples": [sample["timings"][key] for sample in child_samples],
                "summary": _summary([sample["timings"][key] for sample in child_samples]),
            }
            for key in workload_keys
        }
        version_probe = subprocess.run(
            [
                python,
                "-c",
                "import json,platform,sys; print(json.dumps({'version':sys.version.split()[0],"
                "'full':sys.version,'implementation':platform.python_implementation(),"
                "'machine':platform.machine(),'platform':sys.platform,"
                "'gil_disabled':bool(getattr(sys,'_is_gil_enabled',lambda:True)() is False),"
                "'jit_available':bool(getattr(getattr(sys,'_jit',None),'is_available',lambda:False)()),"
                "'jit_enabled':bool(getattr(getattr(sys,'_jit',None),'is_enabled',lambda:False)())}))",
            ],
            cwd=workdir,
            capture_output=True,
            text=True,
            check=True,
        )
        interpreter = json.loads(version_probe.stdout)
        versions_probe = subprocess.run(
            [
                python,
                "-c",
                "import importlib.metadata as m, json, re; "
                "norm=lambda n: re.sub(r'[-_.]+', '-', n).lower(); "
                "versions={norm(d.metadata['Name']): d.version for d in m.distributions() "
                "if d.metadata.get('Name')}; "
                "names=['hermes-plugin-qdrant-memory','qdrant-client','pydantic','pydantic-core',"
                "'numpy','mcp','httpx','portalocker','jsonschema']; "
                "print(json.dumps({name: versions[norm(name)] for name in names if norm(name) in versions}))",
            ],
            cwd=workdir,
            capture_output=True,
            text=True,
            check=True,
        )
        deps = json.loads(versions_probe.stdout)
    records = synthetic_memories(memories, seed)
    dataset_hash = _digest(records)
    return {
        "schema": "qdrant-interpreter-benchmark-v1",
        "measured_at": datetime.now(UTC).isoformat(),
        "python_executable": python,
        "interpreter": interpreter,
        "dependencies": deps,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "runs": runs,
        "seed": seed,
        "dataset": {
            "version": DATASET_VERSION,
            "memories": memories,
            "queries": queries,
            "sha256": dataset_hash,
        },
        "workload_metadata": {
            "threads": child_samples[0]["threads"],
            "gil_disabled": child_samples[0]["gil_disabled"],
            "jit_available": child_samples[0]["jit_available"],
            "jit_enabled": child_samples[0]["jit_enabled"],
            "rss_before_mib": child_samples[0]["rss_before_mib"],
            "rss_after_mib": child_samples[0]["rss_after_mib"],
            "details": child_samples[0]["details"],
        },
        "startup": {
            key: {"samples": values, "summary": _summary(values)} for key, values in startup.items()
        },
        "workload": workload,
    }


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run either the child workload or parent benchmark."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", help="target interpreter executable")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--memories", type=int, default=DEFAULT_MEMORIES)
    parser.add_argument("--queries", type=int, default=DEFAULT_QUERIES)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--output", help="JSON output path")
    parser.add_argument("--child", choices=("cpu", "qdrant", "all"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        return _child(args.child, args.memories, args.queries, args.seed)
    if not args.python:
        parser.error("--python is required unless --child is used")
    if args.runs < 1 or args.memories < 1 or args.queries < 1:
        parser.error("runs, memories and queries must be positive")
    report = run_benchmark(args.python, args.runs, args.memories, args.queries, args.seed)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
