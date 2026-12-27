"""Regression tests for durable capture provenance, session lineage and lookup costs."""

import json

import pytest

from qdrant_memory.ledger import Ledger
from qdrant_memory.models import content_hash
from qdrant_memory.runtime import CaptureReconciliationRequired, WorkDeferred
from qdrant_memory.shared_service import SharedOwner
from qdrant_memory.tools import dispatch

from .standalone.test_capture_revocation import TOKEN, event, setup  # noqa: F401
from .test_lifecycle_ordering_regressions import (
    NEW,
    OLD,
    OWN,
    queue,
    records,
    rt,  # noqa: F401
    run,
    texts,
)


def interrupt_linking(monkeypatch, runtime):
    """Stop event preparation after operations are written but before they are linked."""
    original = runtime.ledger.prepare_event

    def prepare(key, value):
        """Interrupt only the write that links prepared operations."""
        if "operation_keys" in value:
            raise WorkDeferred()
        return original(key, value)

    monkeypatch.setattr(runtime.ledger, "prepare_event", prepare)


def test_capture_operation_and_binding_are_atomic(setup, monkeypatch):  # noqa: F811
    """A failure to record capture provenance also rolls back the operation."""
    runtime, credential, owner, lifecycle = setup
    with runtime.ledger.db:
        runtime.ledger.db.execute(
            """CREATE TRIGGER fail_capture_binding BEFORE INSERT ON ledger_meta
            WHEN NEW.key LIKE 'capture_operation:%'
            BEGIN SELECT RAISE(ABORT, 'synthetic binding failure'); END"""
        )
    with pytest.raises(Exception, match="synthetic binding failure"):
        lifecycle.submit(TOKEN, event())
    assert runtime.ledger.rows("operations") == []
    assert list(runtime.store.scroll()) == []

    with runtime.ledger.db:
        runtime.ledger.db.execute("DROP TRIGGER fail_capture_binding")
    owner.blocked = False
    credential["revoked"] = True
    runtime.recover()
    assert list(runtime.store.scroll()) == []


def test_unlinked_capture_retains_binding_and_obeys_revocation(setup, monkeypatch):  # noqa: F811
    """Recovery finds the authorizing event even before the event links its operations."""
    runtime, credential, owner, lifecycle = setup
    with monkeypatch.context() as patch:
        interrupt_linking(patch, runtime)
        with pytest.raises(WorkDeferred):
            lifecycle.submit(TOKEN, event())
    (operation,) = runtime.ledger.rows("operations")
    assert runtime.ledger.capture_event_for_operation(operation["idempotency_key"]) is not None
    owner.blocked = False
    credential["revoked"] = True
    assert runtime.recover() == 0
    assert list(runtime.store.scroll()) == []


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("revoked", [False, True])
def test_linked_pending_capture_survives_ledger_upgrade(setup, monkeypatch, legacy, revoked):  # noqa: F811
    """Upgrade backfills linked pending captures and still checks their current grants."""
    runtime, credential, owner, lifecycle = setup

    def crash(*args, **kwargs):
        """Leave prepared operations pending."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "commit", crash)
        with pytest.raises(WorkDeferred):
            lifecycle.submit(TOKEN, event())

    ledger = runtime.ledger
    if legacy:
        with ledger.db:
            ledger.db.execute("DELETE FROM ledger_meta WHERE key LIKE 'capture_operation:%'")
            ledger.db.execute("DELETE FROM ledger_backfills WHERE name='operation_events_v1'")
    home = ledger.path.parent.parent
    collection = ledger.collection
    ledger.close()
    runtime.ledger = Ledger(home, collection)
    runtime.store.metrics = runtime.ledger
    owner.blocked = False
    credential["revoked"] = revoked

    assert runtime.recover() == 0
    assert [row.payload["text"] for row in runtime.store.scroll()] == (
        [] if revoked else ["cats are preferred"]
    )


def test_unattributed_owner_capture_is_retained_for_reconciliation(setup, monkeypatch):  # noqa: F811
    """An Owner write without authorization provenance is neither applied nor silently lost."""
    runtime, credential, owner, lifecycle = setup

    def crash(*args, **kwargs):
        """Leave prepared operations pending."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        interrupt_linking(patch, runtime)
        with pytest.raises(WorkDeferred):
            lifecycle.submit(TOKEN, event())
    (operation,) = runtime.ledger.rows("operations")
    with runtime.ledger.db:
        runtime.ledger.db.execute("DELETE FROM ledger_meta WHERE key LIKE 'capture_operation:%'")

    with pytest.raises(CaptureReconciliationRequired):
        runtime.commit([operation["idempotency_key"]])
    retained = runtime.ledger.row("operations", operation["idempotency_key"])
    assert retained["status"] == "FAILED"
    assert json.loads(retained["payload_json"])["text"] == "cats are preferred"
    assert list(runtime.store.scroll()) == []


@pytest.mark.parametrize("legacy", [False, True])
def test_explicit_shared_edit_recovery_remains_authorized(setup, monkeypatch, legacy):  # noqa: F811
    """Explicit shared edits of captured records remain distinct from automatic capture."""
    runtime, credential, owner, lifecycle = setup
    lifecycle.submit(TOKEN, event())
    (record,) = owner.call(TOKEN, "qdrant_memory_search", {"query": "cats"})["memories"]

    def crash(*args, **kwargs):
        """Leave the explicit edit pending."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "commit", crash)
        with pytest.raises(WorkDeferred):
            owner.call(
                TOKEN,
                "qdrant_memory_update",
                {
                    "id": record["id"],
                    "text": "cats and dogs are preferred",
                    "expected_version": record["version"],
                    "request_id": "edit",
                },
            )
    if legacy:
        ledger = runtime.ledger
        with ledger.db:
            ledger.db.execute("DELETE FROM ledger_meta WHERE key LIKE 'capture_operation:%'")
            ledger.db.execute("DELETE FROM ledger_backfills WHERE name='operation_events_v1'")
        ledger._backfill_operation_events()
    (operation,) = runtime.ledger.rows("operations")
    runtime.commit([operation["idempotency_key"]])
    assert [row.payload["text"] for row in runtime.store.scroll()] == [
        "cats and dogs are preferred"
    ]
    # Complete the shared receipt through the existing Owner recovery path.
    SharedOwner(runtime, [credential])


@pytest.mark.parametrize("kind", ["session_end", "checkpoint"])
def test_continuation_lineage_preserves_deletion_boundary(rt, kind):  # noqa: F811
    """A chain of continuation sessions cannot restore content deleted in an ancestor."""
    run(rt, OLD, 1, session="parent")
    identifier = str(records(rt)[0].id)
    dispatch(rt, "qdrant_memory_delete", {"id": identifier}, OWN, "parent")
    rt.ledger.inherit_session_provenance("child", "parent")
    rt.ledger.inherit_session_provenance("grandchild", "child")
    run(rt, "Willow language is English", session="grandchild")
    run(rt, OLD, kind=kind, session="grandchild")
    assert texts(rt) == ["Willow language is English"]

    rt.ledger.reset_session_provenance("grandchild", OWN.user_id)
    run(rt, OLD, kind=kind, session="grandchild", n=2)
    assert texts(rt) == sorted([OLD, "Willow language is English"])


def test_legacy_session_with_unknown_lineage_is_conservative(rt):  # noqa: F811
    """Sessions retained from before lineage tracking cannot restore deleted content."""
    run(rt, OLD, 1, session="legacy")
    identifier = str(records(rt)[0].id)
    dispatch(rt, "qdrant_memory_delete", {"id": identifier}, OWN, "legacy")
    with rt.ledger.db:
        rt.ledger.db.execute("DELETE FROM ledger_backfills WHERE name='operation_events_v1'")
    rt.ledger._backfill_operation_events()
    assert rt.ledger.session_start("legacy") is None
    run(rt, OLD, kind="session_end", session="legacy")
    assert texts(rt) == []


def test_transcript_boundary_is_computed_once_and_persisted(rt, monkeypatch):  # noqa: F811
    """Preparation and recovery reuse one persisted transcript boundary."""
    run(rt, "Willow language is English", 1)
    key = rt.ledger.enqueue_event(
        {
            "kind": "session_end",
            "source": "session_end",
            "scope": OWN.as_dict(),
            "session_id": "s",
            "user": OLD,
            "assistant": "",
            "candidates": [{"text": OLD}, {"text": NEW}],
        }
    )
    calls = []
    original = rt.ledger.session_start

    def counted(session_id):
        """Count transcript boundary queries."""
        calls.append(session_id)
        return original(session_id)

    def crash(*args, **kwargs):
        """Leave the supplementary event prepared."""
        raise WorkDeferred()

    monkeypatch.setattr(rt.ledger, "session_start", counted)
    with monkeypatch.context() as patch:
        patch.setattr(rt, "commit", crash)
        with pytest.raises(WorkDeferred):
            rt.process_event(key)
    saved = json.loads(rt.ledger.row("events", key)["payload_json"])
    assert saved["transcript_start"] == "2000-01-01T00:00:00Z"
    assert rt.recover() == 0
    assert calls == ["s"]
    plan = rt.ledger.db.execute(
        "EXPLAIN QUERY PLAN SELECT created_at FROM events WHERE collection=? AND session_id=?",
        (rt.ledger.collection, "s"),
    ).fetchall()
    assert any("events_by_collection_session" in str(tuple(row)) for row in plan)


@pytest.mark.parametrize("when", ["before", "after_delete"])
def test_revoked_partial_mirror_replacement_requires_reconciliation(setup, monkeypatch, when):  # noqa: F811
    """Revocation after deleting a mirror leaves a visible reconciliation failure."""
    runtime, credential, owner, lifecycle = setup
    authority = lifecycle._authority(TOKEN)
    scope = owner.scope(authority)

    def enqueue(number, text, previous=None):
        """Queue a synthetic Owner builtin notification."""
        return runtime.ledger.enqueue_event(
            {
                "kind": "builtin",
                "source": "owner_lifecycle",
                "session_id": "s",
                "notification_id": str(number),
                "action": "replace" if previous else "add",
                "target": "user",
                "scope": scope.as_dict(),
                "owner_authority": authority,
                "content": text,
                "metadata": ({"previous_content_hash": content_hash(previous)} if previous else {}),
            }
        )

    runtime.process_event(enqueue(1, OLD))
    key = enqueue(2, NEW, OLD)
    if when == "before":
        credential["revoked"] = True
        runtime.process_event(key)
        assert runtime.ledger.row("events", key)["status"] == "CANCELLED"
        assert [row.payload["text"] for row in runtime.store.scroll()] == [OLD]
        return

    original = runtime._apply_group

    def apply(action, group):
        """Revoke the grant immediately after the first half."""
        original(action, group)
        if action == "DELETE":
            credential["revoked"] = True

    monkeypatch.setattr(runtime, "_apply_group", apply)
    with pytest.raises(CaptureReconciliationRequired):
        runtime.process_event(key)
    assert runtime.ledger.row("events", key)["status"] == "FAILED"
    (failed,) = runtime.ledger.rows("operations", "FAILED")
    assert json.loads(failed["payload_json"])["text"] == NEW
    assert json.loads(failed["last_error"])["reason"] == "capture_reconciliation_required"
    assert list(runtime.store.scroll()) == []

    # Restoring the grant and explicitly retrying completes the retained replacement.
    credential["revoked"] = False
    monkeypatch.setattr(runtime, "_apply_group", original)
    runtime.ledger.retry_failed_event(key)
    runtime.process_event(key)
    assert runtime.ledger.row("events", key)["status"] == "COMMITTED"
    assert [row.payload["text"] for row in runtime.store.scroll()] == [NEW]


def test_new_operations_do_not_scan_unfinished_events(rt, monkeypatch):  # noqa: F811
    """New automatic and explicit writes use indexed provenance during commit."""
    statements = []
    rt.ledger.db.set_trace_callback(statements.append)
    try:
        run(rt, OLD, 1)
        identifier = str(records(rt)[0].id)
        pending = queue(rt, NEW, 2, replace=True)
        rt.process_event(pending)
        dispatch(rt, "qdrant_memory_delete", {"id": identifier}, OWN, "s")
    finally:
        rt.ledger.db.set_trace_callback(None)
    # Builtin mirror recovery has its own pre-existing lookup.
    assert not any(
        "instr(payload_json" in statement and '"builtin"' not in statement
        for statement in statements
    )


@pytest.mark.parametrize("origin", ["automatic", "explicit"])
@pytest.mark.parametrize("revoked", [False, True])
def test_legacy_unlinked_owner_deletion_requires_known_authority(
    setup,  # noqa: F811
    monkeypatch,
    origin,
    revoked,
):
    """Legacy unattributed deletions fail closed while explicit shared deletions recover."""
    runtime, credential, owner, lifecycle = setup
    authority = lifecycle._authority(TOKEN)
    scope = owner.scope(authority)
    initial = runtime.ledger.enqueue_event(
        {
            "kind": "builtin",
            "source": "owner_lifecycle",
            "session_id": "s",
            "notification_id": "initial",
            "action": "add",
            "target": "user",
            "scope": scope.as_dict(),
            "owner_authority": authority,
            "content": OLD,
            "metadata": {},
        }
    )
    runtime.process_event(initial)
    (record,) = owner.call(TOKEN, "qdrant_memory_search", {"query": OLD})["memories"]

    def crash(*args, **kwargs):
        """Interrupt before applying the deletion."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        if origin == "automatic":
            removal = runtime.ledger.enqueue_event(
                {
                    "kind": "builtin",
                    "source": "owner_lifecycle",
                    "session_id": "s",
                    "notification_id": "remove",
                    "action": "remove",
                    "target": "user",
                    "scope": scope.as_dict(),
                    "owner_authority": authority,
                    "content": "",
                    "metadata": {"previous_content_hash": content_hash(OLD)},
                }
            )
            interrupt_linking(patch, runtime)
            with pytest.raises(WorkDeferred):
                runtime.process_event(removal)
        else:
            patch.setattr(runtime, "commit", crash)
            with pytest.raises(WorkDeferred):
                owner.call(
                    TOKEN,
                    "qdrant_memory_delete",
                    {
                        "id": record["id"],
                        "expected_version": record["version"],
                        "request_id": "delete",
                    },
                )

    ledger = runtime.ledger
    (operation,) = ledger.rows("operations")
    assert operation["action"] == "DELETE"
    with ledger.db:
        ledger.db.execute("DELETE FROM ledger_meta WHERE key LIKE 'capture_operation:%'")
        ledger.db.execute("DELETE FROM ledger_backfills WHERE name='operation_events_v1'")
    ledger._backfill_operation_events()
    assert ledger.operation_is_legacy(operation["idempotency_key"])

    owner.blocked = False
    credential["revoked"] = revoked
    if origin == "automatic":
        assert runtime.recover() >= 1
        assert ledger.row("events", removal)["status"] in {"FAILED", "CANCELLED"}
        retained = ledger.row("operations", operation["idempotency_key"])
        assert retained["status"] == "FAILED"
        assert json.loads(retained["last_error"])["reason"] == "capture_reconciliation_required"
        assert [row.payload["text"] for row in runtime.store.scroll()] == [OLD]
    else:
        runtime.commit([operation["idempotency_key"]])
        assert ledger.row("operations", operation["idempotency_key"])["status"] == "COMMITTED"
        assert list(runtime.store.scroll()) == []
