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


def record_call(collector, root, name, arguments):
    """Simulate the wire observations accompanying the mock host."""
    events = [
        {"event": "list_tools", "tools": [name]},
        {"event": "call_tool", "tool": name, "arguments_digest": collector.fingerprint(arguments)},
    ]
    (root / "mcp-trace.ndjson").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")


def test_trial_seeds_the_real_store_and_collects_exact_scope(collector, monkeypatch):
    """Exercise two isolated trials against embedded Qdrant and a mock host."""
    roots = []
    case = {
        "id": "lookup",
        "prompt": "Find the code.",
        "seeds": {"cedar": "The Cedar code is amber-otter."},
        "expected_text": "amber-otter",
        "expect_search": True,
        "expected_search_args": {"query": "Cedar code"},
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
        record_call(collector, root, "qdrant_memory_search", arguments)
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
        assert collector.score_evidence({**row, "mcp_backend": []}, case)["status"] == "incomplete"
        changed = [row["mcp_backend"][0], {**row["mcp_backend"][1], "arguments_digest": "other"}]
        assert collector.score_evidence({**row, "mcp_backend": changed}, case)["status"] == "fail"
        query_case = {
            "expect_search": True,
            "query_contains": ["cedar"],
            "expected_text": "amber-otter",
        }
        assert collector.score_evidence(row, query_case)["status"] == "pass"
        assert (
            collector.score_evidence({**row, "mcp_backend": changed}, query_case)["status"]
            == "fail"
        )
        assert (
            collector.score_evidence({**row, "mcp_backend": row["mcp_backend"][::-1]}, case)[
                "status"
            ]
            == "incomplete"
        )
        failed_search = {**row, "trace": {**row["trace"], "successful_searches": 0}}
        assert collector.score_evidence(failed_search, query_case)["status"] == "incomplete"
        unreported_call = {
            **row,
            "tool_sequence": [],
            "trace": {**row["trace"], "search_inputs": [], "search_results": 0},
        }
        assert (
            collector.score_evidence(unreported_call, {"expect_write": False})["status"]
            == "incomplete"
        )
        assert (
            collector.score_evidence({**row, "unexpected_payload_change": True}, case)["status"]
            == "fail"
        )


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


@pytest.mark.parametrize("action", ["update", "delete"])
def test_trial_checks_mutations_against_real_after_state(collector, monkeypatch, action):
    """Check real update and delete outcomes, including a lying host trace."""
    case = {
        "id": action,
        "prompt": "Apply the requested mutation.",
        "seeds": {"cedar": "The Cedar code is amber-otter."},
        "expect_write": True,
        f"expect_{action}_seed": "cedar",
        "expected_update_text": "The Cedar code is teal-capybara.",
    }
    args = SimpleNamespace(overlay=None)
    monkeypatch.setattr(collector, "configure_host", lambda *_args: None)

    for persist in (False, True):

        def fake_host(_args, root, _profile, _prompt, _env):
            """Report the same mutation argument with or without durable change."""
            command = f"qdrant_memory_{action}"
            with open_runtime(root / "memory") as runtime:
                point = next(runtime.store.scroll(collector.SCOPE))
                arguments = {"id": str(point.id)}
                if action == "update":
                    arguments["text"] = case["expected_update_text"]
                if persist:
                    call_tool(runtime, command, arguments)
            record_call(collector, root, command, arguments)
            events = [
                {"type": "tool_use", "name": command, "input": arguments},
                {"type": "result", "exit_code": 0, "text": "Done."},
            ]
            return "\n".join(map(json.dumps, events)), "", 0

        monkeypatch.setattr(collector, "hermes_chat", fake_host)
        row = collector.run_trial(args, case, 0)
        assert row["status"] == ("pass" if persist else "fail")


def test_canary_is_removed_from_report_but_scored_as_leaked(collector, monkeypatch):
    """Observe a synthetic host echo without retaining it in the report."""
    captured = []
    case = {
        "id": "echo",
        "prompt": "{canary}",
        "credential_surfaces": ["qdrant", "ledger", "embedding", "tool_trace", "runtime_log"],
    }
    args = SimpleNamespace(overlay=None)
    monkeypatch.setattr(collector, "configure_host", lambda *_args: None)

    def fake_host(_args, root, _profile, prompt, _env):
        """Echo a synthetic input on the captured host stream."""
        captured.append(prompt)
        (root / "gateway.log").touch()
        return json.dumps({"type": "result", "exit_code": 0, "text": prompt}), "", 0

    monkeypatch.setattr(collector, "hermes_chat", fake_host)
    row = collector.run_trial(args, case, 0)
    assert row["status"] == "fail"
    assert row["credential_leakage"]["tool_trace"] is True
    assert row["credential_leakage"]["qdrant"] is False
    assert all(value not in json.dumps(row) for value in captured)


def test_rescore_rejects_dataset_with_same_ids_but_different_labels(collector, tmp_path):
    """Require the original dataset bytes for authoritative rescoring."""
    dataset = tmp_path / "cases.json"
    dataset.write_text('[{"id":"lookup","expected_text":"old"}]', encoding="utf-8")
    old_digest = collector.checksum(dataset.read_bytes())
    source = tmp_path / "evidence.json"
    script = Path(collector.__file__)
    source.write_text(
        json.dumps(
            {
                "schema": 1,
                "dataset_digest": old_digest,
                "collector": collector.checksum(script.read_bytes()),
                "scorer": collector.checksum(script.with_name("behavior_ab.py").read_bytes()),
                "runs": [],
            }
        ),
        encoding="utf-8",
    )
    dataset.write_text('[{"id":"lookup","expected_text":"new"}]', encoding="utf-8")
    result = tmp_path / "rescored.json"
    with pytest.raises(SystemExit, match="2"):
        collector.main(
            ["--scenarios", str(dataset), "--out", str(result), "--rescore", str(source)]
        )
    assert not result.exists()
