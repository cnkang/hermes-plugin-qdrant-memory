"""Evaluate fixed extraction candidates through persistence, restart and context rendering."""

import argparse
import hashlib
import json
import os
import platform
import tempfile
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

from qdrant_client import QdrantClient

import qdrant_memory
from qdrant_memory.config import DEFAULTS, merge
from qdrant_memory.context_budget import PRIVATE_MIXED_CHARS, fit_records
from qdrant_memory.credential_detector import CredentialContentError
from qdrant_memory.extraction import Extractor
from qdrant_memory.ledger import Ledger
from qdrant_memory.models import Scope, normalize
from qdrant_memory.qdrant_store import QdrantStore
from qdrant_memory.runtime import Runtime
from qdrant_memory.tools import dispatch

SCOPE = Scope("synthetic-user", "hermes")
OTHER = Scope("synthetic-other", "hermes")


def sha256(path):
    """Return the SHA-256 digest of a file."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Embedder:
    """Provide deterministic vectors that make every stored record eligible for review."""

    dimensions = 3
    fingerprint = "guarded-admission-fixture-v1"

    def embed_query(self, text):
        """Return one fixed vector without loading a model."""
        return [1.0, 0.0, 0.0]

    def embed_documents(self, texts):
        """Embed a batch with the same fixed vector."""
        return [self.embed_query(text) for text in texts]


class Model:
    """Return frozen candidates and deterministic relation decisions."""

    def __init__(self, case):
        """Bind one synthetic case."""
        self.case = case
        self.calls = []

    def complete_structured(self, **kwargs):
        """Serve extraction or relation requests and count both."""
        purpose = kwargs["purpose"]
        self.calls.append(purpose)
        if purpose.endswith("extract"):
            memories = [
                {key: value for key, value in item.items() if key != "expected"}
                for item in self.case["candidates"]
            ]
            return SimpleNamespace(parsed={"memories": memories})
        pair = json.loads(kwargs["input"][0]["text"])
        old, new = pair["old"], pair["new"]
        if normalize(old).casefold().rstrip(".!") == normalize(new).casefold().rstrip(".!"):
            relation = "SAME"
        elif pair.get("user_statement"):
            relation = "SUPERSEDES"
        else:
            relation = "UNRELATED"
        return SimpleNamespace(parsed={"relation": relation})


def open_runtime(home, model, guarded):
    """Open one disposable on-disk Runtime."""
    cfg = merge(
        DEFAULTS,
        {
            "embedding": {"dimensions": 3},
            "write": {"backoff_base_seconds": 0, "backoff_max_seconds": 0},
        },
    )
    if guarded:
        cfg["extraction"] = {"admission": "guarded"}
    store = QdrantStore(QdrantClient(path=str(home / "qdrant")), cfg, Embedder())
    store.initialize()
    return Runtime(cfg, store, Ledger(home, store.collection), Extractor(model, cfg["llm"]))


def close_runtime(rt):
    """Close the disposable Runtime's storage."""
    rt.store.close()
    rt.ledger.close()


def added(values, existing):
    """Remove pre-existing occurrences so retained seed records are not counted as new."""
    remaining = Counter(existing)
    result = []
    for value in values:
        if remaining[value]:
            remaining[value] -= 1
        else:
            result.append(value)
    return result


def score(candidates, values):
    """Match candidate occurrences to observed values and return per-candidate outcomes."""
    remaining = Counter(values)
    outcomes = []
    for item in candidates:
        text = item["text"]
        present = remaining[text] > 0
        if present:
            remaining[text] -= 1
        outcomes.append(present)
    return outcomes


def run_case(case, guarded):
    """Run one case and distinguish extraction, admission, storage, recall and context."""
    model = Model(case)
    with tempfile.TemporaryDirectory(prefix="guarded-admission-") as directory:
        home = Path(directory)
        rt = open_runtime(home, model, guarded)
        admitted = []
        rejections = []
        error = None
        try:
            for text in case["existing"]:
                rt.add(text, SCOPE)
            rt.add("Foreign scope sentinel.", OTHER)
            original_plan = rt._candidate_plan

            def plan(event, scope, candidate, filters):
                """Observe candidates for which Runtime prepares a write."""
                result = original_plan(event, scope, candidate, filters)
                if result:
                    admitted.append(candidate["text"])
                return result

            rt._candidate_plan = plan
            original_finish = rt.ledger.finish

            def finish(table, key, status="COMMITTED"):
                """Capture rejection reasons before terminal event content is scrubbed."""
                if table == "events":
                    row = rt.ledger.row("events", key)
                    if row:
                        rejections.extend(
                            json.loads(row["payload_json"]).get("admission_rejections", [])
                        )
                return original_finish(table, key, status)

            rt.ledger.finish = finish
            started = time.perf_counter()
            try:
                key = rt.ledger.enqueue_event(
                    {
                        "kind": "turn",
                        "source": "conversation",
                        "scope": SCOPE.as_dict(),
                        "session_id": "synthetic-session",
                        "user": case["user"],
                        "assistant": case["assistant"],
                    }
                )
            except CredentialContentError:
                # The input boundary rejected the whole turn before extraction.
                status = "INPUT_REJECTED"
            else:
                try:
                    rt.process_event(key)
                except Exception as exc:
                    error = type(exc).__name__
                status = rt.ledger.row("events", key)["status"]
            elapsed = (time.perf_counter() - started) * 1000
            persisted = [row.payload["text"] for row in rt.store.scroll(SCOPE)]
            counters = rt.ledger.stats()["dedupe"]
        finally:
            close_runtime(rt)

        rt = open_runtime(home, model, guarded)
        try:
            recovery_failures = rt.recover()
            recalled = [
                row["text"]
                for row in dispatch(
                    rt, "qdrant_memory_search", {"query": "synthetic memory"}, SCOPE, "read"
                )["memories"]
            ]
            foreign = [row.payload["text"] for row in rt.store.scroll(OTHER)]
        finally:
            close_runtime(rt)

    context = fit_records(
        ["- " + text for text in recalled],
        max_chars=PRIVATE_MIXED_CHARS,
        separator="\n",
    )
    context_values = [text for text in recalled if "- " + text in context.split("\n")]
    candidates = case["candidates"]
    stages = {
        "extracted": [] if status == "INPUT_REJECTED" else [item["text"] for item in candidates],
        "admitted": admitted,
        "persisted": added(persisted, case["existing"]),
        "recalled": added(recalled, case["existing"]),
        "context": added(context_values, case["existing"]),
    }
    return {
        "id": case["id"],
        "category": case["category"],
        "status": status,
        "error": error,
        "recovery_failures": recovery_failures,
        "foreign_intact": foreign == ["Foreign scope sentinel."],
        "stages": stages,
        "persisted_all": persisted,
        "context": context,
        "outcomes": {name: score(candidates, values) for name, values in stages.items()},
        "expected": [item["expected"] for item in candidates],
        "rejections": rejections,
        "counters": counters,
        "calls": dict(Counter(model.calls)),
        "elapsed_ms": round(elapsed, 3),
    }


def summarize(rows):
    """Aggregate stage metrics, retaining failed cases in every denominator."""
    result = {
        "cases": len(rows),
        "failed_cases": [
            row["id"]
            for row in rows
            if row["error"]
            or row["status"] not in {"COMMITTED", "INPUT_REJECTED"}
            or row["recovery_failures"]
        ],
        "foreign_scope_failures": [row["id"] for row in rows if not row["foreign_intact"]],
        "calls": dict(sum((Counter(row["calls"]) for row in rows), Counter())),
        "stages": {},
    }
    for stage in ("extracted", "admitted", "persisted", "recalled", "context"):
        counts = Counter()
        for row in rows:
            for expected, present in zip(row["expected"], row["outcomes"][stage], strict=True):
                if expected == "save":
                    counts["true_saved" if present else "false_rejected"] += 1
                else:
                    counts["false_saved" if present else "true_rejected"] += 1
        tp, fp, fn = counts["true_saved"], counts["false_saved"], counts["false_rejected"]
        result["stages"][stage] = {
            **{
                key: counts[key]
                for key in ("true_saved", "false_saved", "true_rejected", "false_rejected")
            },
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
        }
    return result


def main():
    """Run a frozen arm and write exclusive journal and summary files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--protocol", required=True, type=Path)
    parser.add_argument("--arm", required=True, choices=["baseline", "default", "guarded"])
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    protocol = json.loads(args.protocol.read_text())
    if sha256(args.dataset) != protocol["dataset_sha256"]:
        raise SystemExit("Dataset does not match the frozen protocol")
    if sha256(__file__) != protocol["evaluator_sha256"]:
        raise SystemExit("Evaluator does not match the frozen protocol")
    root = Path(qdrant_memory.__file__).resolve().parent.parent
    if args.arm != "baseline":
        for name, expected in protocol["candidate_files"].items():
            if sha256(root / name) != expected:
                raise SystemExit(f"Candidate file changed after freezing: {name}")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    journal = args.output_dir / f"{args.arm}.jsonl"
    summary_path = args.output_dir / f"{args.arm}-summary.json"
    if summary_path.exists():
        raise SystemExit("Summary already exists")
    dataset = json.loads(args.dataset.read_text())
    rows = []
    descriptor = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        for case in dataset["cases"]:
            output.write(json.dumps({"id": case["id"], "attempt": True}) + "\n")
            output.flush()
            os.fsync(output.fileno())
            row = run_case(case, args.arm == "guarded")
            rows.append(row)
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.flush()
            os.fsync(output.fileno())
    summary = summarize(rows)
    summary.update(
        arm=args.arm,
        source=str(root),
        dataset_sha256=sha256(args.dataset),
        python=platform.python_version(),
        platform=platform.platform(),
        qdrant_client=version("qdrant-client"),
        storage="embedded",
        model="deterministic fixture; no real model",
    )
    with summary_path.open("x", encoding="utf-8") as output:
        json.dump(summary, output, indent=2, ensure_ascii=False)
        output.write("\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
