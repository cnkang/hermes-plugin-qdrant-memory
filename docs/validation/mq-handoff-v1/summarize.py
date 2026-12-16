"""Recheck the local pilot journals without running inference."""

import json
from math import ceil
from pathlib import Path

from pilot import CASES

from scripts.evaluate_final_answers import grade


def summarize(lane, rows):
    """Count only completed exact matches and preserve all scheduled denominators."""
    identity, *cases = rows
    if identity["lane"] != lane or identity["installed"] is not (lane != "C"):
        raise ValueError("Unexpected Runtime source")
    if lane != "A":
        replay, corpus, *cases = cases
        if replay != {"replay": "SKIP", "same_id": True} or corpus["exact_corpus"] is not True:
            raise ValueError("Failed write contract")
    if len(cases) > len(CASES):
        raise ValueError("Unexpected generation")
    wins = []
    for i, row in enumerate(cases, 1):
        correct = grade(row["final"], CASES[i - 1][1])
        if type(row["case"]) is not int or row["case"] != i or row["correct"] is not correct:
            raise ValueError("Unexpected case or grade")
        if correct:
            wins.append(i)
    result = {"scheduled": len(CASES), "complete": len(cases), "wins": wins}
    for key in ("input_tokens", "output_tokens"):
        result[key] = sum(row[key] for row in cases)
    for key in ("retrieval_ms", "total_ms"):
        times = sorted(row[key] for row in cases if row[key] is not None)
        result[key] = (
            [round(times[ceil(p * len(times)) - 1], 2) for p in (0.5, 0.95)] if times else []
        )
    return result


if __name__ == "__main__":
    for lane in "ABC":
        path = Path(__file__).with_name(f"{lane}.jsonl")
        print(lane, summarize(lane, [json.loads(line) for line in path.read_text().splitlines()]))
