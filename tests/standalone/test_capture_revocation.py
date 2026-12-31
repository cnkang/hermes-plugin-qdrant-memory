"""Recheck shared capture grants after extraction and during durable recovery."""

import pytest

from qdrant_memory.owner_lifecycle import OwnerLifecycle
from qdrant_memory.runtime import WorkDeferred
from qdrant_memory.shared_service import SharedOwner

from ..helpers import runtime
from .test_device_grants import grant

TOKEN = "a" * 40


def event(identifier="e1"):
    """Build a synthetic Owner turn."""
    return {
        "event_id": identifier,
        "session_id": "s",
        "kind": "turn_completed",
        "user": "cats are preferred",
        "assistant": "ack",
    }


@pytest.fixture
def setup(tmp_path):
    """Create a disposable shared Owner with a mutable policy."""
    rt = runtime(tmp_path)
    credential = grant(TOKEN, "mac", visibility="project", capture_rule_id="approved")
    owner = SharedOwner(rt, [credential])
    yield rt, credential, owner, OwnerLifecycle(owner)
    rt.store.close()
    rt.ledger.close()


@pytest.mark.parametrize(
    "change",
    [
        {"revoked": True},
        {"expires_at": 1},
        {"permission": "read"},
        {"capture_rule_id": "different"},
    ],
)
def test_revocation_during_extraction_cancels_capture(setup, change):
    """Loss of the original capture authority prevents persistence without blocking others."""
    rt, credential, owner, lifecycle = setup
    original = rt.extractor.extract

    def extract(value):
        """Change the grant while extraction is in progress."""
        credential.update(change)
        return original(value)

    rt.extractor.extract = extract
    result = lifecycle.submit(TOKEN, event())
    assert result["status"] == "CANCELLED"
    assert list(rt.store.scroll()) == []
    assert not owner.blocked
    assert rt.ledger.stats()["dedupe"]["capture_grant_revoked"] == 1
    assert rt.recover() == 0
    assert list(rt.store.scroll()) == []


@pytest.mark.parametrize("applied", [False, True])
def test_revocation_before_prepared_write_recovery(setup, monkeypatch, applied):
    """Recovery discards unapplied revoked writes and acknowledges already applied ones."""
    rt, credential, owner, lifecycle = setup

    def crash(*args, **kwargs):
        """Interrupt before committing prepared operations."""
        raise WorkDeferred()

    with monkeypatch.context() as patch:
        if applied:
            original = rt.ledger.finish

            def finish(table, key, status="COMMITTED"):
                """Interrupt acknowledgement after applying the write."""
                if table == "operations":
                    raise WorkDeferred()
                return original(table, key, status)

            patch.setattr(rt.ledger, "finish", finish)
        else:
            patch.setattr(rt, "commit", crash)
        submitted_event = event()
        with pytest.raises(WorkDeferred):
            lifecycle.submit(TOKEN, submitted_event)

    owner.blocked = False
    credential["revoked"] = True
    assert rt.recover() == 0
    assert [row.payload["text"] for row in rt.store.scroll()] == (
        ["cats are preferred"] if applied else []
    )


def test_rotated_credential_keeps_active_capture_authority(setup):
    """Rotating a credential preserves the same active device authority."""
    rt, credential, owner, lifecycle = setup
    original = rt.extractor.extract

    def extract(value):
        """Rotate only the credential during extraction."""
        credential["token_sha256"] = "b" * 64
        return original(value)

    rt.extractor.extract = extract
    assert lifecycle.submit(TOKEN, event())["status"] == "COMMITTED"
    assert len(list(rt.store.scroll())) == 1


def test_unavailable_policy_fails_closed(setup):
    """An unreadable policy cannot authorize a pending shared write."""
    rt, credential, owner, lifecycle = setup
    original = rt.extractor.extract

    def unavailable():
        """Simulate a policy read failure."""
        raise OSError("unavailable")

    def extract(value):
        """Make the policy unavailable during extraction."""
        owner.grant_loader = unavailable
        return original(value)

    rt.extractor.extract = extract
    submitted_event = event()
    with pytest.raises(PermissionError):
        lifecycle.submit(TOKEN, submitted_event)
    assert list(rt.store.scroll()) == []
