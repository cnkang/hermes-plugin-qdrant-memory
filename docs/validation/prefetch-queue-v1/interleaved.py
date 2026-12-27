"""Compare baseline and optimized prefetch in alternating benchmark runs."""

import json
import os
import statistics
import subprocess
import textwrap
from pathlib import Path

import qdrant_memory.provider as provider
from scripts import benchmark_prefetch_queue as bench

source = subprocess.check_output(["git", "show", "ac38e4b:qdrant_memory/provider.py"], text=True)
start = source.index("    def _run_recall(self, value):")
end = source.index("    def _scope(self, session_id, author=None):")
ns = dict(vars(provider))
exec(compile(textwrap.dedent(source[start:end]), "<baseline-provider>", "exec"), ns)
baseline = ns["_run_recall"]
current = provider.QdrantMemoryProvider._run_recall
rows = []
try:
    for i in range(5):
        for name in ("before", "after") if i % 2 == 0 else ("after", "before"):
            provider.QdrantMemoryProvider._run_recall = baseline if name == "before" else current
            r = bench.run(0.010, 10)
            rows.append({"pair": i, "variant": name, **r})
            print(
                i,
                name,
                round(r["drain_ms"], 2),
                r["query_embeddings"],
                r["qdrant_queries"],
                flush=True,
            )
finally:
    provider.QdrantMemoryProvider._run_recall = current
out = Path("docs/validation/prefetch-queue-v1/interleaved.json")
with out.open("x") as f:
    json.dump(
        {
            "baseline": "ac38e4b",
            "module": provider.__file__,
            "load_average": os.getloadavg(),
            "runs": rows,
        },
        f,
        indent=2,
    )
    f.write("\n")
for name in ("before", "after"):
    vals = [r["drain_ms"] for r in rows if r["variant"] == name]
    print(name, "median", statistics.median(vals), "min", min(vals), "max", max(vals))
