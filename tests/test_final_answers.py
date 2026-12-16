"""Contracts for the local MQ final-answer pilot."""

import json
import sys
from pathlib import Path

import httpx2
import pytest

from scripts import evaluate_final_answers as runner
from scripts.evaluate_final_answers import MODEL, ask, contexts, grade


def test_unknown_requires_an_explicit_well_formed_abstention():
    """A blank, malformed, incomplete or contradictory answer fails closed."""
    assert grade('{"status":"unknown","values":[]}', [])
    for malformed in ("", "{}", "null", '{"status":"answered","values":[]}'):
        assert not grade(malformed, [])
    assert not grade('{"status":"answered","values":["B","A"]}', ["A", "B"])


def test_ranking_is_bound_to_fixture_and_query_order():
    """Reject mismatched datasets and incomplete or reordered ranking rows."""
    fixture = {
        "memories": [{"id": "x", "text": "Fact X"}],
        "queries": [{"expected": ["X"], "relevant_ids": ["x"]}],
    }
    case = {"query_index": 1, "production_top_8": ["x"]}
    report = {"dataset_sha256": "abc", "depth_comparison": {"cases": [case]}}
    assert contexts(fixture, report, "abc") == [["Fact X"]]
    with pytest.raises(ValueError):
        contexts(fixture, report, "def")
    case["query_index"] = 2
    with pytest.raises(ValueError):
        contexts(fixture, report, "abc")
    report["depth_comparison"]["cases"] = []
    with pytest.raises(ValueError):
        contexts(fixture, report, "abc")


def test_truncated_generation_cannot_earn_abstention_credit():
    """An apparently valid final response still requires provider completion."""
    body = {
        "done": True,
        "done_reason": "length",
        "model": MODEL,
        "message": {"content": '{"status":"unknown","values":[]}'},
    }
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json=body))
    with httpx2.Client(base_url="http://example.invalid", transport=transport) as client:
        with pytest.raises(ValueError, match="Incomplete"):
            ask(client, "Which code?", [])


def test_duplicate_keys_cannot_mask_contradictory_values():
    """The last copy of a key must not silently win."""
    assert not grade('{"status":"answered","values":["X"],"status":"unknown","values":[]}', [])


@pytest.mark.parametrize("index, ids", [(True, ["x"]), (1, "x"), (1, ["z"])])
def test_ranking_rejects_ambiguous_index_and_invalid_ids(index, ids):
    """A JSON boolean is not an index and strings are not ranked arrays."""
    data = {
        "memories": [{"id": "x", "text": "Fact X"}],
        "queries": [{"expected": ["X"], "relevant_ids": ["x"]}],
    }
    case = {"query_index": index, "production_top_8": ids}
    report = {"dataset_sha256": "abc", "depth_comparison": {"cases": [case]}}
    with pytest.raises(ValueError, match="production ranking"):
        contexts(data, report, "abc")


@pytest.mark.parametrize("digest", ["synthetic", None])
def test_failed_requests_are_recorded_and_signal_incomplete_run(monkeypatch, tmp_path, digest):
    """Preserve all attempts even if an Ollama response isn't a JSON object."""
    root = Path(__file__).resolve().parents[1]
    dataset = root / "tests/quality/final-answer-heldout-v1.json"
    ranking = root / "docs/validation/mq-final-answer-2026-12-10/main-ranking.json"
    output = tmp_path / "report.json"
    calls = []

    def serve(request):
        if request.url.path == "/api/tags":
            return httpx2.Response(200, json={"models": [{"name": MODEL, "digest": digest}]})
        if request.url.path == "/api/version":
            return httpx2.Response(200, json={"version": "fake"})
        assert request.url.path == "/api/chat"
        calls.append(request)
        if len(calls) == 1:
            return httpx2.Response(200, json=[])
        if len(calls) == 2:
            return httpx2.Response(503)
        return httpx2.Response(
            200,
            json={
                "model": MODEL,
                "done": True,
                "done_reason": "stop",
                "message": {"content": '{"status":"unknown","values":[]}'},
                "prompt_eval_count": 5,
                "eval_count": 2,
            },
        )

    client = httpx2.Client
    monkeypatch.setattr(
        runner.httpx2,
        "Client",
        lambda **kwargs: client(transport=httpx2.MockTransport(serve), **kwargs),
    )
    monkeypatch.setattr(sys, "argv", ["eval", str(dataset), str(ranking), str(output)])
    if digest is None:
        with pytest.raises(ValueError, match="identity"):
            runner.main()
        assert not calls
        assert not output.exists()
        return
    assert runner.main() == 1
    cases = json.loads(output.read_text())["cases"]
    assert len(calls) == len(cases) == 16
    assert [row["error"] for row in cases[:2]] == ["ValueError", "HTTPStatusError"]
    assert not any(row["correct"] for row in cases[:2])
    assert all(row["correct"] for row in cases[-4:])


def test_empty_fixture_cannot_report_a_completed_run():
    """A matching digest alone is not evidence that any questions were attempted."""
    report = {"dataset_sha256": "abc", "depth_comparison": {"cases": []}}
    with pytest.raises(ValueError, match="queries"):
        contexts({"memories": [], "queries": []}, report, "abc")


@pytest.mark.parametrize("alias", ["same", "hardlink", "symlink", "report"])
def test_existing_output_rejected_before_generation(tmp_path, monkeypatch, alias):
    """An output typo must not replace a fixture, ranking, or previous run."""
    root = Path(__file__).resolve().parents[1]
    dataset = root / "tests/quality/final-answer-heldout-v1.json"
    ranking = tmp_path / "ranking.json"
    original = (root / "docs/validation/mq-final-answer-2026-12-10/main-ranking.json").read_bytes()
    ranking.write_bytes(original)
    output = tmp_path / "output.json"
    if alias == "same":
        output = ranking
    elif alias == "hardlink":
        output.hardlink_to(ranking)
    elif alias == "symlink":
        try:
            output.symlink_to(ranking)
        except OSError:
            pytest.skip("symlink creation not available")
    else:
        output.write_bytes(b"prior evidence")
    monkeypatch.setattr(sys, "argv", ["eval", str(dataset), str(ranking), str(output)])
    monkeypatch.setattr(runner.httpx2, "Client", lambda **kw: pytest.fail("unexpected client"))
    with pytest.raises(FileExistsError):
        runner.main()
    assert ranking.read_bytes() == original
    assert output.read_bytes() == (b"prior evidence" if alias == "report" else original)


def test_ambiguous_stop_reason_cannot_hide_truncation():
    """Require a unique provider completion marker, not just a valid answer."""
    body = (
        b'{"model":"qwen3:8b","done":true,"done_reason":"length","done_reason":"stop",'
        b'"message":{"content":"{}"},"prompt_eval_count":4,"eval_count":1}'
    )
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=body))
    with httpx2.Client(base_url="http://example.invalid", transport=transport) as client:
        with pytest.raises(ValueError, match="Duplicate"):
            ask(client, "Which code?", [])
