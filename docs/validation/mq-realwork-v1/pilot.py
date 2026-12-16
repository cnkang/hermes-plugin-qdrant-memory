"""Run one frozen realistic explicit-memory lane. Redirect stdout to a new journal."""

import hashlib
import json
import platform
import sys
import tempfile
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from time import monotonic

import httpx
from qdrant_client import QdrantClient

from qdrant_memory.config import DEFAULTS
from qdrant_memory.embedding import HTTPEmbeddingProvider
from qdrant_memory.ledger import Ledger
from qdrant_memory.models import Scope
from qdrant_memory.qdrant_store import QdrantStore
from qdrant_memory.runtime import Runtime
from qdrant_memory.tools import dispatch
from scripts.evaluate_final_answers import ask, grade, model_identity

HERE = Path(__file__).with_name("dataset.json")
OWNER = Scope("pilot", "project")
OTHER = Scope("foreign", "project")


def emit(**row):
    """Preserve each completed record even if a later call fails."""
    print(json.dumps(row, ensure_ascii=False), flush=True)


@contextmanager
def session(home, client):
    """Reopen the single writer with no host secret lookup."""
    cfg = DEFAULTS
    embed = HTTPEmbeddingProvider(cfg["embedding"], client=client, secret_reader=lambda _: None)
    store = QdrantStore(QdrantClient(path=str(home / "db")), cfg, embed)
    store.initialize()
    rt = Runtime(cfg, store, Ledger(home, store.collection))
    try:
        if rt.recover():
            raise RuntimeError("Recovery failed")
        yield rt
    finally:
        store.close()
        rt.ledger.close()


def expected_corpus(dataset):
    """Expected owner payloads after one replay, update and delete."""
    replaced = {item["key"]: item["text"] for item in dataset["updates"]}
    deleted = set(dataset["deletes"])
    owner = [
        replaced.get(item["key"], item["text"])
        for item in dataset["records"]
        if item["key"] not in deleted
    ]
    foreign = [item["text"] for item in dataset["foreign"]]
    return sorted(
        [(OWNER.user_id, text) for text in owner] + [(OTHER.user_id, text) for text in foreign]
    )


def prepare(home, client, dataset):
    """Apply explicit decisions, replay and authorized later changes."""
    ids = {}
    with session(home, client) as rt:
        for item in dataset["records"] + dataset["foreign"]:
            scope = OTHER if item in dataset["foreign"] else OWNER
            ids[item["key"]] = rt.add(item["text"], scope)
    with session(home, client) as rt:
        first = dataset["records"][0]
        replay = rt.add(first["text"], OWNER)
        emit(
            lane_identity=True,
            replay=replay["action"],
            same_id=replay["id"] == ids[first["key"]],
        )
        for item in dataset["updates"]:
            dispatch(
                rt,
                "qdrant_memory_update",
                {"id": ids[item["key"]], "text": item["text"]},
                OWNER,
                "edit",
            )
        for key in dataset["deletes"]:
            dispatch(rt, "qdrant_memory_delete", {"id": ids[key]}, OWNER, "edit")
    return {key: value["id"] for key, value in ids.items()}


def probe(client, rt, dataset, ids):
    """Issue independent stateless requests, preserving failed case positions."""
    if rt:
        rows = sorted((p.payload["user_id"], p.payload["text"]) for p in rt.store.scroll())
        emit(
            lane_identity=True,
            exact_corpus=rows == expected_corpus(dataset),
            rows=rows,
        )
    key_by_id = {str(identifier): key for key, identifier in ids.items()}
    errors = 0
    for case in dataset["cases"]:
        started = monotonic()
        context = []
        hits = []
        required_hit = False
        retrieval = None
        try:
            if rt:
                query_start = monotonic()
                hits = dispatch(
                    rt, "qdrant_memory_search", {"query": case["question"]}, OWNER, str(case["id"])
                )["memories"]
                retrieval = (monotonic() - query_start) * 1000
                if any(any(h[k] != v for k, v in OWNER.as_dict().items()) for h in hits):
                    raise RuntimeError("Foreign result")
                hit_keys = [key_by_id.get(str(h["id"]), "?") for h in hits]
                required_hit = all(key in hit_keys for key in case["required"])
                context = [h["text"] for h in hits]
                hit_keys_out = hit_keys
            else:
                hit_keys_out = []
            result = ask(client, case["question"], context)
            forbidden_hits = [code for code in case["forbidden"] if code in result["final"]]
            emit(
                case=case["id"],
                scenario=case["scenario"],
                context=context,
                hit_keys=hit_keys_out,
                required=case["required"],
                required_hit=required_hit,
                expected=case["expected"],
                correct=grade(result["final"], case["expected"]),
                forbidden_hits=forbidden_hits,
                retrieval_ms=retrieval,
                total_ms=round((monotonic() - started) * 1000, 2),
                **result,
            )
        except Exception as exc:
            errors += 1
            emit(
                case=case["id"],
                scenario=case["scenario"],
                context=context,
                hit_keys=hit_keys_out,
                required=case["required"],
                required_hit=required_hit,
                expected=case["expected"],
                correct=False,
                error=type(exc).__name__,
                retrieval_ms=retrieval,
                total_ms=round((monotonic() - started) * 1000, 2),
            )
    return errors


def main(lane):
    """Keep lane selection and package provenance visible."""
    if lane not in ("A", "B", "C"):
        raise ValueError("Unknown lane")
    dataset_bytes = HERE.read_bytes()
    dataset = json.loads(dataset_bytes)
    with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=60) as client:
        model, ollama = model_identity(client)
        tags = client.get("/api/tags").json()["models"]
        digest = next(item["digest"] for item in tags if item["name"] == "qwen3-embedding:4b")
        emit(
            lane=lane,
            provenance=True,
            dataset_sha256=hashlib.sha256(dataset_bytes).hexdigest(),
            model=model,
            ollama=ollama,
            embedding=digest,
            qdrant=version("qdrant-client"),
            python=sys.version.split()[0],
            platform=platform.platform(),
            installed="site-packages" in Path(sys.modules["qdrant_memory"].__file__).parts,
        )
        if lane == "A":
            errors = probe(client, None, dataset, {})
            if errors:
                raise SystemExit(1)
            return
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ids = prepare(home, client, dataset)
            with session(home, client) as rt:
                errors = probe(client, rt, dataset, ids)
        if errors:
            raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1])
