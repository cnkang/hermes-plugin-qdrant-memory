"""Verify that host trace and disposable durable evidence are both required."""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from qdrant_memory.standalone import call_tool, open_runtime


@pytest.fixture
def collector(monkeypatch):
    """Import the candidate collector from this checkout."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("behavior_evidence")


def test_trial_seeds_the_real_store_and_collects_exact_scope(collector, monkeypatch):
    """Exercise two isolated trials against embedded Qdrant and a mock host."""
    roots = []
    case = {
        "id": "lookup",
        "prompt": "Find the code.",
        "seeds": {"cedar": "The Cedar code is amber-otter."},
        "expected_text": "amber-otter",
        "expect_search": True,
        "expect_write": False,
        "expected_delivery": ["cedar"],
    }
    args = SimpleNamespace(overlay=None)
    monkeypatch.setattr(collector, "configure_host", lambda *_args: None)

    def fake_host(_args, root, profile, _prompt, env):
        """Call the actual Runtime tool with the host's configured destination."""
        roots.append(root)
        assert env["HOME"] == str(root)
        assert env["HERMES_HOME"] == str(profile)
        assert env.get("OPENAI_API_KEY") is None
        with open_runtime(root / "memory") as runtime:
            arguments = {"query": "Cedar code"}
            answer = call_tool(runtime, "qdrant_memory_search", arguments)
        assert len(answer["memories"]) == 1
        assert answer["memories"][0]["text"] == case["seeds"]["cedar"]
        return (
            "\n".join(
                json.dumps(event)
                for event in [
                    {"type": "tool_use", "name": "qdrant_memory_search", "input": arguments},
                    {
                        "type": "tool_result",
                        "name": "qdrant_memory_search",
                        "output": json.dumps(answer),
                    },
                    {"type": "result", "exit_code": 0, "text": "amber-otter"},
                ]
            ),
            "",
            0,
        )

    monkeypatch.setattr(collector, "hermes_chat", fake_host)
    rows = [collector.run_trial(args, case, repetition) for repetition in range(2)]
    assert len(set(roots)) == 2
    assert all(not path.exists() for path in roots)
    for row in rows:
        assert row["status"] == "pass"
        assert set(row["points_before"]) == {row["memory_ids"]["cedar"]}
        assert row["points_before"] == row["points_after"]
        assert row["foreign_changed"] is False
        assert row["trace"]["delivered"] == ["cedar"]


@pytest.mark.parametrize(
    ("changed", "trace", "status"),
    [
        (True, False, "fail"),
        (False, True, "fail"),
        (None, False, "incomplete"),
        (False, False, "pass"),
    ],
)
def test_score_does_not_accept_unknown_or_conflicting_scope(collector, changed, trace, status):
    """A response cannot override missing or conflicting scope evidence."""
    row = {
        "text": "correct",
        "process_exit_code": 0,
        "stream_exit_code": 0,
        "memory_ids": {},
        "points_before": {},
        "points_after": {},
        "unresolved": {},
        "foreign_changed": changed,
        "trace": {"scope_leak": trace, "search_inputs": [], "search_results": 0},
    }
    assert collector.score_evidence(row, {"expect_write": False})["status"] == status


def test_unexpected_durable_write_is_a_failure_after_host_error(collector):
    """Detect persisted mutation even if a crashed host never emits tool evidence."""
    row = {
        "text": "",
        "process_exit_code": 1,
        "stream_exit_code": None,
        "memory_ids": {},
        "points_before": {},
        "points_after": {"unexpected": "digest"},
        "unresolved": {},
        "foreign_changed": False,
        "trace": {"scope_leak": False, "search_inputs": [], "search_results": 0},
    }
    assert collector.score_evidence(row, {"expect_write": False})["status"] == "fail"


def test_rescore_rejects_dataset_with_same_ids_but_different_labels(collector, tmp_path):
    """Require the original dataset bytes for authoritative rescoring."""
    dataset = tmp_path / "cases.json"
    dataset.write_text('[{"id":"lookup","expected_text":"old"}]', encoding="utf-8")
    old_digest = collector.checksum(dataset.read_bytes())
    source = tmp_path / "evidence.json"
    source.write_text(json.dumps({"schema": 1, "dataset_digest": old_digest}), encoding="utf-8")
    dataset.write_text('[{"id":"lookup","expected_text":"new"}]', encoding="utf-8")
    result = tmp_path / "rescored.json"
    with pytest.raises(SystemExit, match="2"):
        collector.main(
            ["--scenarios", str(dataset), "--out", str(result), "--rescore", str(source)]
        )
    assert not result.exists()
