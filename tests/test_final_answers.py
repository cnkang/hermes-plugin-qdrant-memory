"""Contracts for the local MQ final-answer pilot."""

import httpx
import pytest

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
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    with httpx.Client(base_url="http://example.invalid", transport=transport) as client:
        with pytest.raises(ValueError, match="Incomplete"):
            ask(client, "Which code?", [])
