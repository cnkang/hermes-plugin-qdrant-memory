"""Run the frozen candidate once; use only synthetic data and local embeddings."""

import hashlib
import json
import platform
import subprocess
import tempfile
import time
from pathlib import Path

from policy import merge, variants

from qdrant_memory.models import Scope, payload, point_id
from qdrant_memory.qdrant_store import QdrantStore, build_client
from scripts.evaluate import (
    binary_ndcg,
    evaluation_embedding,
    ollama_residency,
    ranked_memory_ids,
    reciprocal_rank,
    series_summary,
    validate_dataset,
)

HERE = Path(__file__).resolve().parent
ENDPOINT = "http://127.0.0.1:11434"


def main():
    """Score all assigned examples without filtering out unsuccessful retrievals."""
    raw = (HERE / "fixture.json").read_bytes()
    dataset = json.loads(raw)
    validate_dataset(
        {
            **dataset,
            "allow_abstention": True,
            "queries": [{**q, "query": q["current_user"]} for q in dataset["queries"]],
        }
    )
    scope = Scope("phase2-synthetic", "hermes")
    with tempfile.TemporaryDirectory() as home:
        cfg, emb = evaluation_embedding(home, ENDPOINT)
        store = QdrantStore(build_client(cfg), cfg, emb)
        try:
            store.initialize()
            names = {point_id(scope, "manual_tool", m["id"]): m["id"] for m in dataset["memories"]}
            store.upsert(
                [
                    (pid, payload(m["text"], scope, "manual_tool"))
                    for pid, m in zip(names, dataset["memories"], strict=True)
                ]
            )
            results = []
            for i, q in enumerate(dataset["queries"]):
                arms = ["A", "B", "D"]
                for arm in arms[i % 3 :] + arms[: i % 3]:
                    start = time.monotonic()
                    terms = variants(q["current_user"], q["previous_user"])[arm]
                    hits = [
                        ranked_memory_ids(store.search(term, scope, top_k=8), names)
                        for term in terms
                    ]
                    ranked = merge(hits)
                    elapsed = (time.monotonic() - start) * 1000
                    gold = set(q["relevant_ids"])
                    overlap = gold.intersection(ranked)
                    results.append(
                        dict(
                            case=q["id"],
                            arm=arm,
                            terms=terms,
                            hits=hits,
                            ranked=ranked,
                            elapsed_ms=elapsed,
                            gold_count=len(gold),
                            complete=int(gold.issubset(ranked)) if gold else None,
                            recall=len(overlap) / len(gold) if gold else None,
                            hit=int(bool(overlap)) if gold else None,
                            mrr=reciprocal_rank(ranked, gold) if gold else None,
                            ndcg=binary_ndcg(ranked, gold, 8) if gold else None,
                        )
                    )
            summary = {}
            for arm in arms:
                rows = [r for r in results if r["arm"] == arm]
                yes = [r for r in rows if r["gold_count"]]
                multi = [r for r in yes if r["gold_count"] > 1]
                no = [r for r in rows if not r["gold_count"]]
                summary[arm] = {
                    **{
                        k: sum(r[k] for r in yes) / len(yes)
                        for k in ["recall", "hit", "ndcg", "mrr", "complete"]
                    },
                    "multi_complete": [sum(r["complete"] for r in multi), len(multi)],
                    "no_answer_nonempty": [sum(bool(r["ranked"]) for r in no), len(no)],
                    "latency_ms": series_summary([r["elapsed_ms"] for r in rows]),
                    "search_requests": sum(len(r["terms"]) for r in rows),
                }
            out = dict(
                sha=subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=HERE, text=True
                ).strip(),
                python=platform.python_version(),
                platform=platform.platform(),
                dataset_sha256=hashlib.sha256(raw).hexdigest(),
                model=ollama_residency(ENDPOINT, "qwen3-embedding:4b"),
                candidate_k=cfg["search"]["candidate_k"],
                top_k=8,
                summary=summary,
                results=results,
            )
            (HERE / "result.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
            print(json.dumps(summary))
        finally:
            store.close()
            emb.close()


if __name__ == "__main__":
    main()
