"""Synthetic evidence contract. No host adapter or production admission path."""

import json
from pathlib import Path

import pytest

FIXTURE = json.loads(
    (Path(__file__).parent / "quality" / "lesson-evidence-v1.json").read_text(encoding="utf-8")
)


def evaluate_candidate(context, supplied, refs, candidate):
    """Compare one lesson with host-classified artifacts about that same claim."""
    scoped = {
        ref: artifact
        for ref, artifact in supplied.items()
        if (artifact["project"], artifact["revision"]) == (context["project"], context["revision"])
    }
    if any(
        artifact["kind"] in {"ci_result", "user_confirmation"}
        and artifact["verdict"] == "contradicts"
        for artifact in scoped.values()
    ):
        return "review_conflict"
    if not refs:
        return "unverified"
    if any(ref not in supplied for ref in refs):
        return "unknown_reference"
    if any(ref not in scoped for ref in refs):
        return "wrong_context"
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


@pytest.mark.parametrize(
    ("refs", "revision", "expected"),
    [
        ([], "r7", "review_conflict"),
        ([], "r6", "unverified"),
        (["unknown"], "r7", "review_conflict"),
        (["unknown"], "r6", "unknown_reference"),
        (["old"], "r7", "review_conflict"),
        (["old"], "r6", "wrong_context"),
    ],
)
def test_host_conflict_cannot_be_hidden_by_omitting_references(refs, revision, expected):
    """An in-scope host contradiction takes precedence over missing, unknown or stale citations."""
    supplied = {
        "failed": {**FIXTURE["artifacts"]["failed"], "revision": revision},
        "old": FIXTURE["artifacts"]["old"],
    }
    assert evaluate_candidate(FIXTURE["context"], supplied, refs, FIXTURE["lesson"]) == expected
