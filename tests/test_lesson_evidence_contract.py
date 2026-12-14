"""Synthetic evidence contract. No host adapter or production admission path."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.shadow_lesson import evaluate_candidate

FIXTURE = json.loads(
    (Path(__file__).parent / "quality" / "lesson-evidence-v1.json").read_text(encoding="utf-8")
)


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
    ("proposal", "decision"),
    [
        ({"lesson": FIXTURE["lesson"], "refs": ["confirmation"]}, "match"),
        ({"lesson": FIXTURE["lesson"], "refs": ["forged"]}, "unknown_reference"),
        ({"lesson": FIXTURE["lesson"], "refs": ["confirmation"], "context": {}}, "invalid_input"),
        ({"lesson": FIXTURE["lesson"], "refs": []}, "unverified"),
        ({"lesson": FIXTURE["lesson"], "refs": [], "verified": True}, "invalid_input"),
        ({"lesson": "api_key=" + "a" * 32, "refs": ["confirmation"]}, "sensitive_input"),
    ],
)
def test_shadow_cli(tmp_path, proposal, decision):
    """Exercise the explicit command with a disposable home and record-free output."""
    bundle = tmp_path / "host.json"
    bundle.write_text(
        json.dumps(
            {
                "context": FIXTURE["context"],
                "artifacts": {"confirmation": FIXTURE["artifacts"]["confirmation"]},
            }
        )
    )
    run = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.shadow_lesson", "--host-bundle", str(bundle)],
        cwd=Path(__file__).resolve().parents[1],
        input=json.dumps(proposal),
        text=True,
        capture_output=True,
        env={"HOME": str(tmp_path), "PATH": os.defpath},
        check=False,
    )
    assert run.returncode == int(decision == "invalid_input")
    assert json.loads(run.stdout) == {
        "purpose": "qdrant-memory.lesson",
        "shadow_decision": decision,
    }
    assert run.stderr == ""
    assert list(tmp_path.iterdir()) == [bundle]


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


@pytest.mark.parametrize("text", ["\u200b", "\x00", "\ud800", "Aster\udc00"])
def test_empty_or_malformed_text_cannot_match_even_if_echoed(text):
    """An exact echo cannot turn invisible or unencodable text into evidence."""
    supplied = {"confirmation": {**FIXTURE["artifacts"]["confirmation"], "text": text}}
    assert (
        evaluate_candidate(FIXTURE["context"], supplied, ["confirmation"], text) == "invalid_input"
    )


@pytest.mark.parametrize(
    "extra",
    [{}, {"text": None}, {"text": 42}, {"text": "\u200b"}, {"text": "\x00"}, {"text": "\ud800"}],
)
def test_invalid_supporting_confirmation_cannot_borrow_a_match(extra):
    """One valid citation cannot make a second malformed confirmation valid."""
    confirmed = FIXTURE["artifacts"]["confirmation"]
    other = {key: value for key, value in confirmed.items() if key != "text"}
    supplied = {"confirmation": confirmed, "other": {**other, **extra}}
    assert (
        evaluate_candidate(FIXTURE["context"], supplied, list(supplied), FIXTURE["lesson"])
        == "invalid_input"
    )
