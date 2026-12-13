"""Negative controls for the disposable longitudinal-storage evaluator."""

import json

import pytest

from qdrant_memory.runtime import Runtime
from scripts import evaluate_timeline_growth as growth


def test_reordered_fixture_cannot_pass(tmp_path, monkeypatch):
    """The same number of rows is not the same alternating-user assignment."""
    path = "tests/fixtures/retrieval-scale-v1.json"
    fixture = json.loads((growth.ROOT / path).read_bytes())
    fixture["memories"].reverse()
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(json.dumps(fixture), encoding="utf-8")
    monkeypatch.setattr(growth, "ROOT", tmp_path)
    monkeypatch.setattr(growth, "run", lambda *_: pytest.fail("unexpected measurement"))
    with pytest.raises(ValueError, match="fixture order or content"):
        growth.main()


@pytest.mark.parametrize("fault", ["replay", "scope"])
def test_growth_rejects_false_passes(fault, monkeypatch, capsys):
    """Neither changing the replay key nor misrouting records may earn PASS."""
    real_submit = growth.submit
    real_fill = growth.fill
    calls = 0

    def submit(*args):
        nonlocal calls
        calls += 1
        if calls == 3 and fault == "replay":
            return "unrelated-event"
        return real_submit(*args)

    def fill(rt, memories, start, end):
        if fault == "scope" and start == 0:
            memories = list(memories)
            memories[0], memories[1] = memories[1], memories[0]
        return real_fill(rt, memories, start, end)

    monkeypatch.setattr(growth, "submit", submit)
    monkeypatch.setattr(growth, "fill", fill)
    reason = "replay identity" if fault == "replay" else "scoped corpus"
    with pytest.raises(ValueError, match=reason):
        growth.main()
    assert '"result": "PASS"' not in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["add", "duplicate", "delete"])
def test_growth_rejects_wrong_mutation_identity(fault, monkeypatch, capsys):
    """Correct final contents cannot excuse returning another user's point ID."""
    real_add, real_dispatch = Runtime.add, growth.dispatch
    other_id = None

    def add(rt, text, scope, *args, **kwargs):
        nonlocal other_id
        result = real_add(rt, text, scope, *args, **kwargs)
        if scope == growth.SCOPES[1]:
            other_id = result["id"]
        elif other_id and (fault, result["action"]) in {("add", "ADD"), ("duplicate", "SKIP")}:
            return {**result, "id": other_id}
        return result

    def dispatch(*args):
        result = real_dispatch(*args)
        return {**result, "id": other_id}

    monkeypatch.setattr(Runtime, "add", add)
    if fault == "delete":
        monkeypatch.setattr(growth, "dispatch", dispatch)
    with pytest.raises(ValueError, match=f"{fault} identity"):
        growth.main()
    assert '"result": "PASS"' not in capsys.readouterr().out


def test_growth_pass_follows_all_checkpoints(capsys):
    """The real embedded positive control must earn its final verdict."""
    growth.main()
    header, *sessions, result = map(json.loads, capsys.readouterr().out.splitlines())
    assert header["ordered_texts_sha256"] == growth.TEXTS_SHA256
    assert [(r["session"], r["distractors"], r["writes"]) for r in sessions] == [
        (1, 100, 100),
        (2, 360, 260),
        (3, 360, 0),
    ]
    assert result == {"result": "PASS"}
