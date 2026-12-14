"""Deterministic controls for the temporal probe; no expectation that a defect persists."""

import json

import pytest

from scripts import evaluate_temporal_correction as probe


@pytest.mark.parametrize(
    "case, point", [("replay", "900"), ("revert", "300"), ("delete", "absent")]
)
def test_distinct_final_actions(case, point, tmp_path):
    """Check real embedded outcomes through a full restart, not receipt strings."""
    result = probe.run_case(case, tmp_path)
    assert result["result"] == "PASS"
    assert result["observation"]["point"] == point
    assert result["restart_agrees"]


@pytest.mark.parametrize("case, day", [("late", 1), ("conflict", 3)])
def test_conflicting_turn_is_not_exact_replay(case, day, tmp_path, monkeypatch):
    """Pin both source times and the design's independent correction target."""
    calls = []
    real_turn = probe.turn

    def record(*args):
        key = real_turn(*args)
        calls.append((args[2], args[4], key))
        return key

    monkeypatch.setattr(probe, "turn", record)
    result = probe.run_case(case, tmp_path)
    assert calls[-1][:2] == (day, f"Confirmed: {probe.OLD}")
    assert len({key for _, _, key in calls}) == len(calls) == 5
    assert probe.EXPECTED[case] == probe.NEW
    observed = result["observation"]
    assert result["restart_agrees"]
    assert result["intermediate_ok"]
    assert observed["independent"]
    assert observed["other_intact"]
    assert observed["isolated"]
    assert observed["search_matches_store"]
    preserved = observed["point"] == "900" and observed["no_self_link"] and observed["exact_family"]
    assert result["result"] == ("PASS" if preserved else "FAIL")


@pytest.mark.parametrize(
    "field",
    ["current", "no_self_link", "independent", "other_intact", "isolated", "search_matches_store"],
)
def test_single_failure_blocks_pass(tmp_path, monkeypatch, field):
    """A single wrong invariant must fail even if it survives restart."""
    real_exercise = probe.exercise
    real_observe = probe.observe

    def perturb(rt, case):
        ok = real_exercise(rt, case)
        monkeypatch.setattr(probe, "observe", lambda *args: {**real_observe(*args), field: False})
        return ok

    monkeypatch.setattr(probe, "exercise", perturb)
    result = probe.run_case("replay", tmp_path)
    assert result["restart_agrees"]
    assert result["result"] == "FAIL"


def test_execution_errors_are_counted_and_sanitized(capsys, monkeypatch):
    """A failed setup must not silently shrink the denominator or leak exception content."""

    def fail_one(case, home):
        if case == "late":
            raise ValueError("synthetic private detail")
        return {"case": case, "result": "PASS"}

    monkeypatch.setattr(probe, "run_case", fail_one)
    assert probe.main() == 1
    _, *rows = map(json.loads, capsys.readouterr().out.splitlines())
    assert [row["case"] for row in rows] == ["replay", "late", "conflict", "revert", "delete"]
    assert rows[1] == {"case": "late", "result": "ERROR", "error": "ValueError"}


@pytest.mark.parametrize("case", ["replay", "revert", "delete"])
@pytest.mark.parametrize("extra", [probe.OLD, probe.NEW])
def test_additional_ttl_cannot_hide_behind_a_correct_target(tmp_path, case, extra):
    """Two agreeing reads can still deliver an additional stale or duplicate row."""
    from qdrant_memory.models import payload, point_id

    rt = probe.open_timeline(tmp_path)
    try:
        assert probe.exercise(rt, case)
        other_id = point_id(probe.OWNER, "manual_tool", "second-fact")
        rt.store.upsert([(other_id, payload(extra, probe.OWNER, "manual_tool"))])
        observation = probe.observe(rt, probe.EXPECTED[case])
        assert observation["search_matches_store"]
        assert observation["current"]
        assert not observation["exact_family"]
        assert not probe.passes(observation)
    finally:
        probe.close_timeline(rt)
