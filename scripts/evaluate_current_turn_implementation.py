"""Verify the implemented opt-in recall path against the frozen synthetic scenarios."""

import argparse
import json
import tempfile
from pathlib import Path

import qdrant_memory
from scripts.evaluate_current_turn import Harness, load_frozen, run_case, summarize


def main():
    """Run the actual provider with current-turn recall enabled and save raw results."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "holdout"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=0.15)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    data = load_frozen(args.split)
    rows = []
    with tempfile.TemporaryDirectory(prefix="current-turn-implementation-") as home:
        h = Harness(data, home)
        original_open = h.open

        def enable():
            """Apply the same fixture threshold and timeout after opening the provider."""
            h.p.cfg["search"]["current_turn"] = {
                "enabled": True,
                "timeout_seconds": args.timeout,
                "min_score": 0.65,
            }

        def reopen(session):
            """Reapply opt-in settings after a simulated provider restart."""
            original_open(session)
            enable()

        h.open = reopen
        enable()
        try:
            for case in data["cases"]:
                # Candidate A calls the provider directly. With the option enabled,
                # this exercises the production implementation rather than the prototype.
                row = run_case(h, case, "A")
                row["candidate"] = "implementation"
                rows.append(row)
                with h.p._condition:
                    while getattr(h.p, "_current_recall", None) is not None:
                        h.p._condition.wait(1)
        finally:
            h.close()

    projected = [{**row, "candidate": "A"} for row in rows]
    summary = summarize(projected)["A"]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            {
                "split": args.split,
                "timeout_seconds": args.timeout,
                "provider": str(Path(qdrant_memory.__file__).resolve()),
                "summary": summary,
                "rows": rows,
            },
            stream,
            ensure_ascii=False,
            indent=2,
        )
        stream.write("\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
