"""Regression tests for delayed extraction, transcript replay and metadata retention."""

import pytest

from qdrant_memory.models import content_hash
from qdrant_memory.runtime import WorkDeferred
from qdrant_memory.tools import dispatch

from .test_lifecycle_timeline import SCOPES, close_timeline, open_timeline

OWN, OTHER = SCOPES
OLD = "Willow cache TTL is 300 seconds"
NEW = "Willow cache TTL is 900 seconds"
THIRD = "Willow cache TTL is 600 seconds"


class Model:
    """Extract one controlled fact and classify Willow cache corrections."""

    def extract(self, event):
        """Return the supplied synthetic candidate."""
        return [
            {
                "text": event["user"],
                "category": [],
                "importance": 0.5,
                "replacement_intent": event.get("replace", False),
            }
        ]

    def relation(self, old, new, *, user_statement=None):
        """Classify facts about the same synthetic attribute."""
        if old == new:
            return "SAME"
        if old.split(" is ")[0] == new.split(" is ")[0]:
            return "SUPERSEDES" if user_statement else "CONFLICT"
        return "UNRELATED"


@pytest.fixture
def rt(tmp_path):
    """Open a disposable embedded Runtime with controlled extraction."""
    runtime = open_timeline(tmp_path)
    runtime.extractor = Model()
    yield runtime
    if getattr(runtime, "_closed_for_test", False):
        return
    close_timeline(runtime)


def queue(rt, text, day=None, *, kind="turn", replace=False, session="s", scope=OWN, n=0):
    """Persist an event without processing it."""
    source = {"turn": "conversation", "session_end": "session_end", "checkpoint": "pre_compress"}[
        kind
    ]
    event = {
        "kind": kind,
        "source": source,
        "scope": scope.as_dict(),
        "session_id": session,
        "user": text,
        "assistant": "",
        "replace": replace,
        "n": n,
    }
    if kind == "checkpoint":
        event["extract"] = True
    if day is not None:
        event["created_at"] = f"2000-01-{day:02}T00:00:00Z"
    key = rt.ledger.enqueue_event(event)
    if day is not None:
        with rt.ledger.db:
            rt.ledger.db.execute(
                "UPDATE events SET created_at=? WHERE event_id=?", (event["created_at"], key)
            )
    return key


def run(rt, text, day=None, **kwargs):
    """Persist and process one synthetic event."""
    key = queue(rt, text, day, **kwargs)
    rt.process_event(key)
    assert rt.ledger.row("events", key)["status"] == "COMMITTED"
    return key


def records(rt, scope=OWN):
    """Read all stored records in one scope."""
    return list(rt.store.scroll(scope))


def texts(rt, scope=OWN):
    """Read stored text values in one scope."""
    return sorted(row.payload["text"] for row in records(rt, scope))


@pytest.mark.parametrize("late", [OLD, THIRD])
@pytest.mark.parametrize("replace", [False, True])
def test_delayed_turn_cannot_replace_or_conflict_with_newer_fact(rt, late, replace):
    """A delayed correction or conflict preserves the newer value and other scopes."""
    run(rt, OLD, 1)
    run(rt, OLD, 1, scope=OTHER)
    run(rt, NEW, 3, replace=True)
    run(rt, late, 2, replace=replace)
    assert texts(rt) == [NEW]
    assert texts(rt, OTHER) == [OLD]


def test_pending_extraction_cannot_overwrite_later_explicit_edit(rt):
    """An explicit edit made while a turn is queued wins over that earlier turn."""
    identifier = rt.add(OLD, OWN)["id"]
    pending = queue(rt, NEW, replace=True)
    dispatch(rt, "qdrant_memory_update", {"id": identifier, "text": THIRD}, OWN, "s")
    rt.process_event(pending)
    assert texts(rt) == [THIRD]
    run(rt, NEW, replace=True, n=1)
    assert texts(rt) == [NEW]


def test_repeated_ordered_corrections_allow_intentional_reversion(rt):
    """Later explicit corrections can repeatedly restore an earlier value."""
    run(rt, OLD, 1)
    identifier = str(records(rt)[0].id)
    for day, text in enumerate((NEW, OLD, NEW, OLD), 2):
        run(rt, text, day, replace=True)
        assert texts(rt) == [text]
        assert str(records(rt)[0].id) == identifier


@pytest.mark.parametrize("kind", ["session_end", "checkpoint"])
def test_supplementary_transcript_respects_deletion_and_edits(rt, kind):
    """Re-reading a session transcript cannot undo deletion or a later correction."""
    run(rt, OLD, 1)
    run(rt, "Willow language is English", 1)
    by_text = {row.payload["text"]: str(row.id) for row in records(rt)}
    dispatch(
        rt,
        "qdrant_memory_delete",
        {"id": by_text["Willow language is English"]},
        OWN,
        "s",
    )
    run(rt, NEW, 3, replace=True)
    run(rt, "Willow language is English", kind=kind)
    run(rt, OLD, kind=kind, replace=True)
    assert texts(rt) == [NEW]

    # A new direct statement remains an intentional way to recreate deleted content.
    run(rt, "Willow language is English", n=2)
    assert texts(rt) == sorted([NEW, "Willow language is English"])


@pytest.mark.parametrize("kind", ["session_end", "checkpoint"])
def test_supplementary_transcript_still_captures_new_facts_and_corrections(rt, kind):
    """Supplementary extraction retains its ability to capture previously missed facts."""
    run(rt, OLD, 1, session="previous")
    run(rt, "Willow language is English", 2, session="current")
    run(rt, NEW, 3, kind=kind, replace=True, session="current")
    run(rt, "Willow retrospective kept the static cache", 3, kind=kind, session="current")
    assert texts(rt) == sorted(
        [NEW, "Willow language is English", "Willow retrospective kept the static cache"]
    )


def test_deleting_corrected_record_fences_previous_values_across_sources(rt):
    """An older cross-source event cannot restore any earlier value of a deleted record."""
    run(rt, OLD, 1)
    run(rt, NEW, 2, replace=True)
    identifier = str(records(rt)[0].id)
    dispatch(rt, "qdrant_memory_delete", {"id": identifier}, OWN, "s")
    run(rt, OLD, 1, kind="session_end", session="other-session")
    run(rt, OLD, 1, kind="turn", session="different", n=3)
    assert texts(rt) == []
    assert rt.ledger.is_delete_fenced(
        "another-point", OWN, "2000-01-01T00:00:00Z", content_hash(OLD)
    )
    assert not rt.ledger.is_delete_fenced(
        "another-point", OTHER, "2000-01-01T00:00:00Z", content_hash(OLD)
    )
    run(rt, OLD, scope=OTHER)
    assert texts(rt, OTHER) == [OLD]


@pytest.mark.parametrize("applied", [False, True])
def test_prepared_automatic_update_recovery(rt, monkeypatch, applied):
    """Recovery preserves newer edits and acknowledges writes already applied before a crash."""
    run(rt, OLD, 1)
    identifier = str(records(rt)[0].id)
    key = queue(rt, NEW, 2, replace=True)

    def crash(*args, **kwargs):
        """Simulate an interrupted durable phase."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        if applied:
            original = rt.ledger.finish

            def finish(table, item, status="COMMITTED"):
                """Interrupt acknowledgement after the vector write."""
                if table == "operations":
                    raise WorkDeferred()
                return original(table, item, status)

            patch.setattr(rt.ledger, "finish", finish)
        else:
            patch.setattr(rt, "commit", crash)
        with pytest.raises(WorkDeferred):
            rt.process_event(key)

    if not applied:
        dispatch(rt, "qdrant_memory_update", {"id": identifier, "text": THIRD}, OWN, "s")
    assert rt.recover() == 0
    assert texts(rt) == ([NEW] if applied else [THIRD])
    assert rt.ledger.row("events", key)["status"] == "COMMITTED"


def test_automatic_correction_preserves_record_metadata(rt):
    """Record-level metadata survives correction while value-specific annotations expire."""
    identifier = rt.add(
        OLD,
        OWN,
        metadata={
            "project": "Willow",
            "custom": {"team": "platform"},
            "valid_from": "2000-01-01T00:00:00Z",
            "valid_until": "2030-01-01T00:00:00Z",
            "confidence": 0.8,
            "last_confirmed_at": "2000-01-01T00:00:00Z",
            "source_type": "user",
        },
    )["id"]
    run(rt, NEW, replace=True)
    saved = rt.store.get(identifier, OWN).payload
    assert saved["text"] == NEW
    assert saved["metadata"] == {
        "project": "Willow",
        "custom": {"team": "platform"},
        "write_origin": "turn",
    }
    assert saved["schema_version"] == 1


def test_explicit_edit_recovery_is_not_treated_as_transcript_replay(rt, monkeypatch):
    """An explicit edit remains authorized even when it inherits transcript metadata."""
    run(rt, OLD, kind="session_end", session="initial")
    identifier = str(records(rt)[0].id)

    def crash(*args, **kwargs):
        """Leave the explicit edit prepared."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        patch.setattr(rt, "commit", crash)
        with pytest.raises(WorkDeferred):
            dispatch(rt, "qdrant_memory_update", {"id": identifier, "text": NEW}, OWN, "s")
    assert rt.recover() == 0
    assert texts(rt) == [NEW]
