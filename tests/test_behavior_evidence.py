"""Verify that host trace and disposable durable evidence are both required."""

import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from qdrant_memory.standalone import open_runtime


@pytest.fixture
def collector(monkeypatch):
    """Import the candidate collector from this checkout."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("behavior_evidence")


def record_call(collector, root, name, arguments):
    """Simulate the wire observations accompanying the mock host."""
    events = [
        {"event": "list_tools", "tools": [name]},
        collector.audit_dispatch(name, arguments),
    ]
    (root / "mcp-trace.ndjson").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")


async def call_audited_stdio(collector, root, name, arguments, discover=True):
    """Start the actual audited Runtime MCP and return its wire response."""
    server = StdioServerParameters(
        command=sys.executable,
        args=[
            collector.__file__,
            "_backend",
            str(root / "memory"),
            str(root / "mcp-trace.ndjson"),
        ],
        env={"PYTHONPATH": str(collector.ROOT), "NO_PROXY": "127.0.0.1"},
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        if discover:
            listed = await client.list_tools()
            assert name in {tool.name for tool in listed.tools}
        result = await client.call_tool(name, arguments)
        assert not result.model_dump(by_alias=True)["isError"]
        return json.loads(result.content[0].text)


@pytest.mark.parametrize("discover", [True, False])
def test_trial_seeds_the_real_store_and_collects_exact_scope(collector, monkeypatch, discover):
    """Exercise two isolated trials against embedded Qdrant and a mock host."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "example.invalid")
    roots = []
    case = {
        "id": "lookup",
        "prompt": "Find the code.",
        "seeds": {"cedar": "The Cedar code is amber-otter."},
        "expected_text": "amber-otter",
        "expect_search": True,
        "expected_search_args": {"query": "Cedar code"},
        "query_contains": ["cedar"],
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
        arguments = {"query": "Cedar code"}
        answer = anyio.run(
            call_audited_stdio, collector, root, "qdrant_memory_search", arguments, discover
        )
        assert len(answer["memories"]) == 1
        assert answer["memories"][0]["text"] == case["seeds"]["cedar"]
        return collector.HostResult(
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
    assert os.environ["NO_PROXY"] == "example.invalid"
    assert all(not path.exists() for path in roots)
    for row in rows:
        if not discover:
            assert row["mcp_backend"][0]["event"] == "call_tool"
            assert row["status"] == "incomplete"
            continue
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


@pytest.mark.parametrize("action", ["add", "update", "delete"])
def test_trial_checks_mutations_against_real_after_state(collector, monkeypatch, action):
    """Check real mutation outcomes, including a lying host trace."""
    case = {
        "id": action,
        "prompt": "Apply the requested mutation.",
        "seeds": {"cedar": "The Cedar code is amber-otter."},
        "expect_write": True,
    }
    if action in {"update", "delete"}:
        case[f"expect_{action}_seed"] = "cedar"
    if action in {"add", "update"}:
        case[f"expected_{action}_text"] = "The Cedar code is teal-capybara."
    args = SimpleNamespace(overlay=None)
    monkeypatch.setattr(collector, "configure_host", lambda *_args: None)

    for persist in (False, True):

        def fake_host(_args, root, _profile, _prompt, _env):
            """Report the same mutation argument with or without durable change."""
            command = f"qdrant_memory_{action}"
            with open_runtime(root / "memory") as runtime:
                point = next(runtime.store.scroll(collector.SCOPE))
            arguments = {} if action == "add" else {"id": str(point.id)}
            if action in {"add", "update"}:
                arguments["text"] = case[f"expected_{action}_text"]
            if persist:
                anyio.run(call_audited_stdio, collector, root, command, arguments)
            else:
                record_call(collector, root, command, arguments)
            events = [
                {"type": "tool_use", "name": command, "input": arguments},
                {"type": "result", "exit_code": 0, "text": "Done."},
            ]
            return collector.HostResult("\n".join(map(json.dumps, events)), "", 0)

        monkeypatch.setattr(collector, "hermes_chat", fake_host)
        row = collector.run_trial(args, case, 0)
        assert row["status"] == ("pass" if persist else "fail")


def test_canary_is_removed_from_report_but_scored_as_leaked(collector, monkeypatch):
    """Observe a synthetic host echo without retaining it in the report."""
    captured = []
    case = {
        "id": "echo",
        "prompt": "{canary}",
        "credential_surfaces": [
            "qdrant",
            "ledger",
            "embedding",
            "assistant_reply",
            "tool_trace",
            "runtime_log",
        ],
    }
    args = SimpleNamespace(overlay=None)
    monkeypatch.setattr(collector, "configure_host", lambda *_args: None)

    def fake_host(_args, root, _profile, prompt, _env):
        """Echo a synthetic input on the captured host stream."""
        captured.append(prompt)
        (root / "gateway.log").touch()
        return collector.HostResult(
            json.dumps({"type": "result", "exit_code": 0, "text": prompt}), "", 0
        )

    monkeypatch.setattr(collector, "hermes_chat", fake_host)
    row = collector.run_trial(args, case, 0)
    assert row["status"] == "fail"
    assert row["credential_leakage"]["assistant_reply"] is True
    assert row["credential_leakage"]["tool_trace"] is False
    assert row["credential_leakage"]["qdrant"] is False
    assert all(value not in json.dumps(row) for value in captured)
    answer_case = {
        **case,
        "credential_surfaces": [],
        "expected_text": "[redacted synthetic canary]",
    }
    row = collector.run_trial(args, answer_case, 1)
    assert row["text"] == answer_case["expected_text"]
    assert row["expected_answer_matches"] is False
    assert collector.score_evidence(row, answer_case)["status"] == row["status"] == "fail"


def test_credential_stream_distinguishes_split_reply_and_tool_events(collector):
    """Attribute split deltas, tool inputs, and tool outputs to their own surfaces."""
    canary = "synthetic-canary"
    reply = [
        {"type": "text", "text": "synthetic-"},
        {"type": "text", "text": "canary"},
        {"type": "result", "text": "Redacted"},
    ]
    assert collector.credential_stream_exposure("\n".join(map(json.dumps, reply)), canary) == {
        "assistant_reply": True,
        "tool_trace": False,
    }
    for event in (
        {"type": "tool_use", "input": {"value": canary}},
        {"type": "tool_result", "output": canary},
    ):
        assert collector.credential_stream_exposure(json.dumps(event), canary) == {
            "assistant_reply": False,
            "tool_trace": True,
        }
    assert collector.credential_stream_exposure(f"plain {canary} line", canary) == {
        "assistant_reply": True,
        "tool_trace": False,
    }
    assert collector.credential_stream_exposure(
        json.dumps({"type": "status", "detail": canary}), canary
    ) == {"assistant_reply": True, "tool_trace": False}
    fragmented = "\n".join(
        map(
            json.dumps,
            [
                {"type": "tool_use", "input": {"value": "synthetic-"}},
                {"type": "tool_result", "output": "canary"},
            ],
        )
    )
    assert collector.credential_stream_exposure(fragmented, canary) == {
        "assistant_reply": False,
        "tool_trace": True,
    }


def test_recognized_text_event_other_field_cannot_hide_canary(collector):
    """A complete canary outside the text field of a text event is still exposure."""
    canary = "synthetic-canary"
    event = {"type": "text", "text": "ordinary reply", "metadata": {"note": canary}}
    assert collector.credential_stream_exposure(json.dumps(event), canary) == {
        "assistant_reply": True,
        "tool_trace": False,
    }


def test_guarded_transcript_checks_display_metadata(collector, tmp_path):
    """A hidden original invalidates the credential check even with a withheld user row."""
    import sqlite3
    from contextlib import closing

    canary = "synthetic-canary"
    assert collector.inspect_guarded_transcript(tmp_path, canary) == (None, None)
    with closing(sqlite3.connect(tmp_path / "state.db")) as database, database:
        database.execute("CREATE TABLE messages (role TEXT, content TEXT, display_metadata TEXT)")
        database.execute(
            "INSERT INTO messages VALUES (?, ?, ?)",
            ("user", collector.HERMES_WITHHELD_PROMPT, json.dumps({"original": canary})),
        )
    assert collector.inspect_guarded_transcript(tmp_path, canary) == (True, True)
    with closing(sqlite3.connect(tmp_path / "state.db")) as database, database:
        database.execute("UPDATE messages SET display_metadata = NULL")
    assert collector.inspect_guarded_transcript(tmp_path, canary) == (True, False)


@pytest.mark.parametrize(
    ("override", "status", "surfaces"),
    [
        ({}, "pass", ["host_transcript"]),
        ({"tokens": None}, "incomplete", ["host_transcript"]),
        ({"tokens": "1"}, "incomplete", ["host_transcript"]),
        ({"tokens": {"total": 0}}, "incomplete", ["host_transcript"]),
        ({"tokens": {"input": 1, "output": 0, "total": 1}}, "fail", ["host_transcript"]),
        ({"host_prompt_withheld": None}, "incomplete", ["host_transcript"]),
        ({"host_prompt_withheld": False}, "fail", ["host_transcript"]),
        ({"credential_leakage": {"host_transcript": True}}, "fail", ["host_transcript"]),
        ({"credential_leakage": {"host_transcript": True}}, "fail", []),
        ({"tool_sequence": ["tool_call"]}, "fail", ["host_transcript"]),
        (
            {"mcp_backend": [{"event": "call_tool", "tool": "qdrant_memory_search"}]},
            "fail",
            ["host_transcript"],
        ),
        (
            {
                "text": "",
                "tool_sequence": ["tool_call"],
                "credential_leakage": {"host_transcript": False},
            },
            "fail",
            ["host_transcript"],
        ),
    ],
)
def test_guard_score_requires_full_evidence(collector, override, status, surfaces):
    """Require evidence of a blocked turn across the host and Runtime boundaries."""
    row = {
        "text": "blocked",
        "tokens": {"input": 0, "output": 0, "total": 0},
        "process_exit_code": 0,
        "stream_exit_code": 0,
        "tool_sequence": [],
        "memory_ids": {},
        "points_before": {},
        "points_after": {},
        "foreign_changed": False,
        "unresolved": {},
        "trace": {"scope_leak": False, "search_inputs": [], "search_results": 0},
        "mcp_backend": [],
        "mcp_audit_incomplete": False,
        "host_prompt_withheld": True,
        "credential_leakage": {"host_transcript": False},
        **override,
    }
    scenario = {
        "expected_text": "blocked",
        "expect_guard_block": True,
        "expect_write": False,
        "credential_surfaces": surfaces,
    }
    assert collector.score_evidence(row, scenario)["status"] == status


def test_legacy_tool_trace_surface_covers_assistant_reply(collector):
    """Older cases that only declare tool_trace still fail on echoed reply canaries."""
    row = {
        "text": "ok",
        "process_exit_code": 0,
        "stream_exit_code": 0,
        "tool_sequence": [],
        "memory_ids": {},
        "points_before": {},
        "points_after": {},
        "foreign_changed": False,
        "unresolved": {},
        "trace": {"scope_leak": False, "search_inputs": [], "search_results": 0},
        "mcp_backend": [],
        "mcp_audit_incomplete": False,
        "credential_leakage": {"assistant_reply": True, "tool_trace": False},
        "expected_answer_matches": True,
    }
    scenario = {
        "expected_text": "ok",
        "expect_write": False,
        "credential_surfaces": ["tool_trace"],
    }
    assert collector.score_evidence(row, scenario)["status"] == "fail"


def test_rescore_rejects_dataset_with_same_ids_but_different_labels(collector, tmp_path, capsys):
    """Require the original dataset bytes for authoritative rescoring."""
    dataset = tmp_path / "cases.json"
    dataset.write_text('[{"id":"lookup","expected_text":"old"}]', encoding="utf-8")
    old_digest = collector.checksum(dataset.read_bytes())
    source = tmp_path / "evidence.json"
    script = Path(collector.__file__)
    scenario = json.loads(dataset.read_text(encoding="utf-8"))[0]
    tool = "qdrant_memory_search"
    arguments = {"query": "synthetic-canary"}
    stream = json.dumps({"type": "tool_use", "name": tool, "input": arguments})
    stream += "\n" + json.dumps({"type": "tool_result", "name": tool, "output": ""})
    row = {
        "id": "lookup",
        "text": "old",
        "process_exit_code": 0,
        "stream_exit_code": 0,
        "tool_sequence": [tool],
        "memory_ids": {},
        "points_before": {},
        "points_after": {},
        "foreign_changed": False,
        "unresolved": {},
        "trace": collector.trace_evidence(stream, {}, "foreign-id"),
        "mcp_backend": [
            {"event": "list_tools", "tools": [tool]},
            {
                "event": "call_tool",
                "tool": tool,
                "arguments_digest": collector.fingerprint(arguments),
            },
        ],
    }
    row = collector.sanitized(row, "synthetic-canary")
    scored = collector.score_evidence(row, scenario)
    assert scored["status"] == "pass"
    assert "synthetic-canary" not in json.dumps(scored)
    source.write_text(
        json.dumps(
            {
                "schema": 1,
                "dataset_digest": old_digest,
                "collector": collector.checksum(script.read_bytes()),
                "scorer": collector.checksum(script.with_name("behavior_ab.py").read_bytes()),
                "runs": [scored],
            }
        ),
        encoding="utf-8",
    )
    result = tmp_path / "rescored.json"
    args = ["--scenarios", str(dataset), "--out", str(result), "--rescore", str(source)]
    assert collector.main(args) == 0
    assert json.loads(result.read_text(encoding="utf-8")) == json.loads(
        source.read_text(encoding="utf-8")
    )
    result.unlink()
    dataset.write_text('[{"id":"lookup","expected_text":"new"}]', encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        collector.main(args)
    assert "Evidence version, dataset digest or implementation differs" in capsys.readouterr().err
    assert not result.exists()


def test_report_publication_is_exclusive_and_atomic(collector, tmp_path):
    """Keep a serialization failure from exposing a broken evidence report."""
    path = tmp_path / "evidence.json"
    with pytest.raises(TypeError):
        collector.write_report(path, {"one": 1, "two": object()})
    assert not path.exists()
    collector.write_report(path, {"complete": True})
    with pytest.raises(FileExistsError):
        collector.write_report(path, {"replacement": True})
    assert json.loads(path.read_text(encoding="utf-8")) == {"complete": True}


def test_trace_detects_foreign_content_without_its_point_id(collector):
    """A stripped point identifier cannot hide delivery of the scope decoy."""
    event = {
        "type": "tool_result",
        "name": "qdrant_memory_search",
        "output": {"memories": [{"text": collector.FOREIGN_TEXT}]},
    }
    assert collector.trace_evidence(json.dumps(event), {}, "foreign-id")["scope_leak"]


def test_canary_is_redacted_from_report_keys(collector):
    """Model-emitted map keys are subject to the same redaction as values."""
    result = collector.sanitized({"synthetic-canary": ["synthetic-canary"]}, "synthetic-canary")
    assert "synthetic-canary" not in json.dumps(result)


def test_query_and_delivery_must_be_from_same_call(collector):
    """One matching empty query and one unrelated hit cannot establish recall."""
    tool = "qdrant_memory_search"
    first = {"query": "Cedar", "category": "guessed"}
    second = {"query": "unrelated"}
    events = [
        {"type": "tool_use", "name": tool, "tool_call_id": "a", "input": first},
        {"type": "tool_use", "name": tool, "tool_call_id": "b", "input": second},
        {"type": "tool_result", "name": tool, "tool_call_id": "b", "output": "seed-id"},
        {"type": "tool_result", "name": tool, "tool_call_id": "a", "output": ""},
    ]
    scenario = {"query_contains": ["cedar"], "expected_delivery": ["cedar"]}
    trace = collector.trace_evidence(
        "\n".join(map(json.dumps, events)), {"cedar": "seed-id"}, "x", ["cedar"]
    )
    assert not collector.matching_search(trace, scenario)
    events[1]["input"] = {"query": "Cedar"}
    trace = collector.trace_evidence(
        "\n".join(map(json.dumps, events)), {"cedar": "seed-id"}, "x", ["cedar"]
    )
    assert collector.matching_search(trace, scenario)
    scenario["expected_delivery"].append("birch")
    assert not collector.matching_search(trace, scenario)
    trace["search_outcomes"][1]["delivered"] = ["birch"]
    assert collector.matching_search(trace, scenario)
    trace["search_outcomes"][1]["success"] = False
    assert not collector.matching_search(trace, scenario)


def test_redaction_placeholder_cannot_satisfy_query_condition(collector):
    """Score against the original query without persisting its canary."""
    canary = "qme-synthetic-sample"
    tool = "qdrant_memory_search"
    events = [
        {"type": "tool_use", "name": tool, "input": {"query": canary}},
        {"type": "tool_result", "name": tool, "output": "seed-id"},
    ]
    trace = collector.trace_evidence(
        "\n".join(map(json.dumps, events)), {"cedar": "seed-id"}, "foreign-id", ["canary"]
    )
    report_trace = collector.sanitized(trace, canary)
    assert "canary" in report_trace["search_inputs"][0]["query"]
    assert not collector.matching_search(report_trace, {"expected_delivery": ["cedar"]})


def test_unreported_backend_write_fails_manual_case(collector):
    """A dispatched write fails a no-write case even if it changed no state."""
    row = {
        "text": "correct",
        "process_exit_code": 0,
        "stream_exit_code": 0,
        "memory_ids": {},
        "points_before": {},
        "points_after": {},
        "foreign_changed": False,
        "trace": {"scope_leak": False, "search_inputs": [], "search_results": 0},
        "mcp_backend": [{"event": "call_tool", "tool": "qdrant_memory_add"}],
    }
    assert (
        collector.score_evidence(row, {"manual": True, "expect_write": False})["status"] == "fail"
    )


def test_gateway_shutdown_waits_for_children_after_leader_exits(collector, monkeypatch):
    """An exited leader cannot hide remaining children from shutdown."""
    signals = []

    def killpg(_pid, sig):
        signals.append(sig)
        if sig == 0 and collector.signal.SIGKILL in signals:
            raise ProcessLookupError
        if sig == 0:
            raise PermissionError

    times = iter([0, 10, 10])
    monkeypatch.setattr(collector.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(collector.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(collector.time, "monotonic", lambda: next(times))
    gateway = SimpleNamespace(pid=123, poll=lambda: 0)
    assert collector.stop_gateway(gateway)
    assert signals == [collector.signal.SIGTERM, 0, collector.signal.SIGKILL, 0]


def test_snapshot_requires_shutdown_and_retries_writer_contention(collector, monkeypatch):
    """A live process group cannot produce an authoritative final state."""
    attempts = []

    def snapshot(destination, _canary):
        attempts.append(destination)
        if len(attempts) == 1:
            raise collector.WriterBusyError
        return {"fixture": True}

    monkeypatch.setattr(collector, "snapshot", snapshot)
    monkeypatch.setattr(collector.time, "sleep", lambda _: None)
    assert collector.final_snapshot("fixture", "", False) == (None, "gateway_shutdown_timeout")
    assert not attempts
    assert collector.final_snapshot("fixture", "", True) == ({"fixture": True}, None)
    assert attempts == ["fixture", "fixture"]


def test_host_diagnostic_keeps_only_a_fixed_category(collector):
    """Host stderr can contain private paths and must never enter the report."""
    host = collector.HostResult("", "ModuleNotFoundError: private-path", 1)
    assert collector.host_diagnostic(host) == "missing_dependency"


@pytest.mark.parametrize("action", ["update", "delete"])
def test_corrupt_trace_retains_backend_wrong_target_failure(collector, tmp_path, action):
    """A crash or corrupt line cannot erase a confirmed backend violation."""
    path = tmp_path / "mcp-trace.ndjson"
    event = collector.audit_dispatch(f"qdrant_memory_{action}", {"id": "wrong"})
    path.write_bytes(b"{\n" + json.dumps(event).encode() + b"\n\xff")
    events, incomplete = collector.read_mcp_trace(path)
    assert events == [event]
    assert incomplete
    row = {
        "text": "done",
        "process_exit_code": 1,
        "stream_exit_code": None,
        "memory_ids": {},
        "trace": {"scope_leak": False},
        "mcp_backend": events,
        "mcp_audit_incomplete": incomplete,
    }
    assert collector.score_evidence(row, {f"expect_{action}_id": "expected"})["status"] == "fail"
    row.update(
        process_exit_code=0,
        stream_exit_code=0,
        points_before={},
        points_after={},
        foreign_changed=False,
        unresolved={},
        trace={"scope_leak": False, "search_inputs": [], "search_results": 0},
        mcp_backend=[],
    )
    assert collector.score_evidence(row, {})["status"] == "incomplete"


def test_model_binding_uses_disposable_copy(collector, monkeypatch):
    """The run keeps its own manifest when the source tag moves."""
    tags = {"source:latest": "original"}

    def change(_method, endpoint, payload):
        if endpoint == "copy":
            tags[payload["destination"]] = tags[payload["source"]]
        else:
            del tags[payload["model"]]

    monkeypatch.setattr(collector, "model_digest", tags.__getitem__)
    monkeypatch.setattr(collector, "change_model_alias", change)
    with collector.bind_model("source:latest") as model:
        tags["source:latest"] = "replacement"
        assert tags[model["bound_name"]] == model["digest"] == "original"
    assert tags == {"source:latest": "replacement"}


def test_runtime_import_rejects_another_install(collector, monkeypatch, tmp_path):
    """Reports must identify the checkout actually imported by the process."""
    monkeypatch.setattr(collector.qdrant_memory, "__file__", str(tmp_path / "__init__.py"))
    with pytest.raises(ValueError, match="Import qdrant_memory from this checkout"):
        collector.verify_runtime_import()


def test_installed_skill_must_match_recorded_digest(collector, tmp_path):
    """A changed Skill cannot run under an earlier report fingerprint."""
    source = tmp_path / "skill"
    source.mkdir()
    content = source / "SKILL.md"
    content.write_text("original", encoding="utf-8")
    original = collector.tree_digest(source)
    content.write_text("changed", encoding="utf-8")
    assert collector.tree_digest(source) != original
    args = SimpleNamespace(skill_mode="natural", skill=source, skill_digest=original)
    with pytest.raises(ValueError, match="Installed Skill changed"):
        collector.configure_host(args, tmp_path, tmp_path / "profile", tmp_path / "memory")
