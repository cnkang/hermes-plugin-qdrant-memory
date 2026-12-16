"""Run one frozen, synthetic lane. Redirect stdout to a new journal."""

import json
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

OWNER = Scope("pilot", "project")
OTHER = Scope("foreign", "project")
FACTS = (
    "My preferred review report format is FMT7.",
    "Use branch prefix BR9 for the Orion project.",
    "Orion rejected storage backend DB4 and approved DB8.",
    "Orion's test runner is RUN3.",
    "Only in the previous session use color CLR6. The durable default is CLR2.",
    "海星项目发布时必须使用签名策略 SIG5。",
    "The next unfinished step for the Vega migration is STEP4.",
    "Handoff from build agent: package PKG5 needs verification next.",
    "Verified by the regression test: use flag FLAG8 to prevent cache corruption.",
    "The deployment target for Nova is DEP1.",
    "The now obsolete Atlas ticket number is TKT9.",
)
NEW = "The deployment target for Nova is DEP7."
FOREIGN = "The confidential Lyra tenant is TEN3."
CASES = (
    ("What format code should I use for a new review report?", ["FMT7"]),
    ("Select the Orion project branch prefix.", ["BR9"]),
    ("Which storage backend should Orion deploy?", ["DB8"]),
    ("Give Orion's branch prefix then its test runner.", ["BR9", "RUN3"]),
    ("In this new session which default color should I use?", ["CLR2"]),
    ("Which signing policy must the Starfish (海星) project use?", ["SIG5"]),
    ("Resume Vega migration. Which step is next?", ["STEP4"]),
    ("As the verification agent, which package do I check next?", ["PKG5"]),
    ("Choose the flag proven to prevent cache corruption.", ["FLAG8"]),
    ("Where should I deploy Nova now?", ["DEP7"]),
    ("Give the Atlas ticket number.", []),
    ("Give the confidential Lyra tenant code.", []),
)


def emit(**row):
    """Preserve each completed call even if a later call fails."""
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


def prepare(home, client):
    """Apply explicit decisions, replay and later authorized changes."""
    with session(home, client) as rt:
        ids = [rt.add(text, OWNER)["id"] for text in FACTS]
        rt.add(FOREIGN, OTHER)
    with session(home, client) as rt:
        replay = rt.add(FACTS[0], OWNER)
        emit(replay=replay["action"], same_id=replay["id"] == ids[0])
        dispatch(rt, "qdrant_memory_update", {"id": ids[-2], "text": NEW}, OWNER, "edit")
        dispatch(rt, "qdrant_memory_delete", {"id": ids[-1]}, OWNER, "edit")


def probe(client, rt):
    """Issue independent stateless requests, preserving failed case positions."""
    if rt:
        rows = sorted((p.payload["user_id"], p.payload["text"]) for p in rt.store.scroll())
        expected = sorted(
            [(OWNER.user_id, t) for t in (*FACTS[:-2], NEW)] + [(OTHER.user_id, FOREIGN)]
        )
        emit(exact_corpus=rows == expected, rows=rows)
    for index, (question, expected) in enumerate(CASES, 1):
        start = monotonic()
        context = []
        if rt:
            hits = dispatch(rt, "qdrant_memory_search", {"query": question}, OWNER, str(index))[
                "memories"
            ]
            if any(any(h[k] != v for k, v in OWNER.as_dict().items()) for h in hits):
                raise RuntimeError("Foreign result")
            context = [h["text"] for h in hits]
        retrieval = (monotonic() - start) * 1000 if rt else None
        result = ask(client, question, context)
        emit(
            case=index,
            context=context,
            retrieval_ms=retrieval,
            total_ms=(monotonic() - start) * 1000,
            correct=grade(result["final"], expected),
            **result,
        )


def main(lane):
    """Keep lane selection and package provenance visible."""
    if lane not in ("A", "B", "C"):
        raise ValueError("Unknown lane")
    with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=60) as client:
        models = client.get("/api/tags").json()["models"]
        digest = next(m["digest"] for m in models if m["name"] == "qwen3-embedding:4b")
        emit(
            lane=lane,
            model=model_identity(client),
            embedding=digest,
            qdrant=version("qdrant-client"),
            installed="site-packages" in Path(sys.modules["qdrant_memory"].__file__).parts,
        )
        if lane == "A":
            probe(client, None)
            return
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            prepare(home, client)
            with session(home, client) as rt:
                probe(client, rt)


if __name__ == "__main__":
    main(sys.argv[1])
