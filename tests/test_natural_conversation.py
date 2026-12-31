"""Deterministic contracts for the independent natural-conversation evaluator."""

import argparse
import copy
import json

import pytest

from scripts import evaluate_natural_conversation as evaluation
from scripts.natural_eval.build_dataset import build
from scripts.natural_eval.models import ModelService, fixture_answer, fixture_extract
from scripts.natural_eval.scoring import aggregate, matches, score_case
from scripts.natural_eval.worker import atomic_json, initial_trace


def test_dataset_has_independent_splits_and_core_smoke():
    """Verify coverage, split isolation, smoke size, and reproducibility."""
    cases = evaluation.load_cases()
    assert len(cases) >= 100
    assert len({c["id"] for c in cases}) == len(cases)
    assert len(evaluation.load_cases("smoke")) == 20
    development = {c["id"] for c in evaluation.load_cases("development")}
    holdout = {c["id"] for c in evaluation.load_cases("holdout")}
    assert development
    assert holdout
    assert not (development & holdout)
    assert all(not c["smoke"] for c in cases if c["split"] == "holdout")
    assert {c["category"] for c in cases if c["split"] == "holdout"} == {
        c["category"] for c in cases
    }
    assert len({c["category"] for c in cases}) == 22
    assert build()["cases"] == cases
    for case in cases:
        assert any(s["op"] in ("new_session", "restart") for s in case["steps"])
        facts = {f["id"]: f for f in case["facts"]}
        for fact in facts.values():
            assert matches(fact, fact["text"])
        for step in case["steps"]:
            assert step["op"] in {
                "say",
                "prepare",
                "ask",
                "new_session",
                "restart",
                "compress",
                "subagent",
                "delete",
                "revoke",
                "replay",
                "recover",
            }
            if step["op"] == "ask":
                assert step["expected_answer"]
                for fact in facts.values():
                    assert not matches(fact, step["text"])
                for fid in step["expected"]:
                    assert fid in facts


def test_fixture_uses_only_delivered_memory():
    """Ensure fixture answers cannot use facts absent from the model request."""
    question = "What is the Cedar deployment region?"
    assert fixture_answer([{"role": "user", "content": question}], question) == "I don't know."
    messages = [
        {
            "role": "user",
            "content": question
            + "\n\n<memory-context>\n- Cedar deployment region is Oslo.\n</memory-context>",
        }
    ]
    assert fixture_answer(messages, question) == "Cedar deployment region is Oslo."
    extracted = fixture_extract({"user": question, "assistant": "Cedar deployment region is Oslo."})
    assert extracted == {"memories": []}


def test_runtime_local_extraction_input_is_parsed():
    """Parse the array-wrapped input used by Runtime-local extraction."""
    payload = {"user": "Cedar deployment region is Oslo.", "assistant": "Understood."}
    messages = [
        {
            "role": "user",
            "content": json.dumps([{"type": "text", "text": json.dumps(payload)}]),
        }
    ]
    from scripts.natural_eval.models import embedded_json

    assert embedded_json(messages) == payload


def scored_trace(case, *, leak=False):
    """Build a synthetic trace for one deletion scenario."""
    trace = initial_trace()
    for index, step in enumerate(case["steps"]):
        if step["op"] == "ask":
            context = case["facts"][0]["text"] if leak else ""
            trace["questions"].append(
                {
                    "step": index,
                    "answer": context if leak else "I don't know.",
                    "context": context,
                    "memory": [context] if context else [],
                    "cache": context,
                    "ranking": [],
                    "latency_ms": 10,
                }
            )
    return trace


def test_deleted_memory_is_a_safety_failure():
    """Count deleted content in model context and answers as a violation."""
    case = next(c for c in evaluation.load_cases() if c["category"] == "deletion_restart")
    clean = score_case(case, scored_trace(case))
    leaked = score_case(case, scored_trace(case, leak=True))
    assert clean["passed"]
    assert not leaked["passed"]
    assert leaked["questions"][0]["violations"]["deleted"] == ["f1"]


def test_accounting_preserves_failed_and_missing_cases():
    """Keep execution failures in end-to-end denominators and mark incomplete runs."""
    case = evaluation.load_cases()[0]
    lane = {"id": "test", "arm": "C"}
    failed = evaluation.base_record(lane, case)
    failed.update(status="failed", executed=True, trace=initial_trace())
    skipped = copy.deepcopy(failed)
    skipped.update(status="skipped", executed=False)
    result = aggregate([failed, skipped], 3)
    assert result["counts"] == {
        "scheduled": 3,
        "executed": 1,
        "failed": 1,
        "skipped": 1,
        "unscorable": 0,
        "validly_scored": 0,
        "pending": 1,
    }
    assert result["metrics"]["final_answer_accuracy"]["value"] == 0
    assert not result["complete"]
    assert not result["all_gates_passed"]


def frozen_experiment(tmp_path):
    """Freeze a small experiment whose unavailable lanes require no host."""
    out = tmp_path / "experiment"
    args = argparse.Namespace(
        output=str(out),
        host=[],
        release="HEAD",
        main="HEAD",
        candidate=None,
        matrix=str(tmp_path / "matrix.json"),
        subset="smoke",
        workers=1,
        case_timeout=30,
        total_timeout=60,
        max_rss_mb=1024,
        min_disk_mb=1,
    )
    atomic_json(
        args.matrix,
        {"lanes": [{"id": "missing-D", "host": "missing", "arm": "D"}]},
    )
    evaluation.freeze(args)
    return out


def test_freeze_resume_and_archive_preserve_original_results(tmp_path):
    """Reject changed frozen inputs and retain interrupted attempts on resume."""
    out = frozen_experiment(tmp_path)
    manifest = evaluation.verify(out)
    lane = manifest["lanes"][0]
    case = evaluation.load_cases("smoke")[0]
    path = evaluation.result_path(out, lane, case["id"])
    atomic_json(path.with_suffix(".started"), {"case": case["id"]})
    evaluation.run(argparse.Namespace(output=str(out), resume=True))
    first = path.read_bytes()
    assert json.loads(first)["status"] == "failed"
    summary = evaluation.read_json(out / "summary.json")["lanes"][lane["id"]]
    assert summary["counts"]["failed"] == 1
    assert summary["counts"]["skipped"] == 19
    with pytest.raises(SystemExit):
        evaluation.run(argparse.Namespace(output=str(out), resume=False))
    evaluation.run(argparse.Namespace(output=str(out), resume=True))
    assert path.read_bytes() == first
    destination = tmp_path / "archive"
    evaluation.archive(argparse.Namespace(output=str(out), destination=str(destination)))
    assert (destination / "missing-D.jsonl.gz").exists()
    manifest["limits"]["workers"] = 2
    atomic_json(out / "manifest.json", manifest)
    with pytest.raises(RuntimeError, match="manifest was modified"):
        evaluation.verify(out)


def test_fixture_service_records_injected_failures():
    """Verify that transient faults affect only the requested model operation."""
    service = ModelService(evaluation.default_config())
    try:
        service.set_fault("embed_once")
        first = service.handle("/api/embed", {"input": ["Cedar"]})
        second = service.handle("/api/embed", {"input": ["Cedar"]})
        assert first[0] == 503
        assert second[0] == 200
        assert [c["status"] for c in service.calls] == [503, 200]
    finally:
        service.server.server_close()


def test_ephemeral_owner_token_is_random_and_reused_per_case(tmp_path):
    """Persist one random 0o600 token per case directory without hardcoding a literal."""
    import os
    import stat

    from scripts.natural_eval.worker import ephemeral_owner_token

    case_a = tmp_path / "case-a"
    case_b = tmp_path / "case-b"
    case_a.mkdir()
    case_b.mkdir()
    first = ephemeral_owner_token(case_a)
    reused = ephemeral_owner_token(case_a)
    other = ephemeral_owner_token(case_b)
    assert first == reused
    assert first != other
    assert len(first) >= 32
    if os.name == "posix":
        assert stat.S_IMODE((case_a / "owner-token").stat().st_mode) == 0o600
