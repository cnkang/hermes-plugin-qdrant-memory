"""Synthetic evidence contract. No host adapter or production admission path."""

import json
from pathlib import Path

import pytest

FIXTURE = json.loads(
    (Path(__file__).parent / "quality" / "lesson-evidence-v1.json").read_text(encoding="utf-8")
)


def evaluate_candidate(context, supplied, refs, candidate):
    """Compare one lesson with host-classified artifacts about that same claim."""
    if not refs:
        return "unverified"
    if any(ref not in supplied for ref in refs):
        return "unknown_reference"
    scoped = {
        ref: artifact
        for ref, artifact in supplied.items()
        if (artifact["project"], artifact["revision"]) == (context["project"], context["revision"])
    }
    if any(ref not in scoped for ref in refs):
        return "wrong_context"
    if any(
        artifact["kind"] in {"ci_result", "user_confirmation"}
        and artifact["verdict"] == "contradicts"
        for artifact in scoped.values()
    ):
        return "review_conflict"
    for ref in refs:
        artifact = scoped[ref]
        if (
            artifact["kind"] == "user_confirmation"
            and artifact["verdict"] == "supports"
            and artifact.get("text") == candidate
        ):
            return "match"
    return "unverified"


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda case: case["id"])
def test_lesson_evidence(case):
    """Score each case using only the artifacts supplied for its turn."""
    supplied = {ref: FIXTURE["artifacts"][ref] for ref in case["supplied"]}
    assert (
        evaluate_candidate(
            FIXTURE["context"], supplied, case["refs"], case.get("candidate", FIXTURE["lesson"])
        )
        == case["expected"]
    )
