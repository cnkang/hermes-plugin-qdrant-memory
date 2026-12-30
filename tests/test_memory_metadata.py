"""Contracts for optional memory annotations and lifecycle time guards."""

import pytest

from qdrant_memory.lifecycle_guard import newer, replacement_metadata, transcript_time
from qdrant_memory.memory_metadata import validate_metadata, validity
from qdrant_memory.models import Scope

from .helpers import runtime

SCOPE = Scope("alice", "hermes")


def test_annotations_round_trip_and_validity_bounds(tmp_path):
    """Validated annotations persist in schema v1 and describe exclusive end bounds."""
    rt = runtime(tmp_path)
    try:
        metadata = {
            "valid_from": "2020-01-01T00:00:00Z",
            "valid_until": "2021-01-01T00:00:00Z",
            "supersedes": "previous-record",
            "source_type": "user",
            "confidence": 0.9,
            "project": "Atlas",
            "last_confirmed_at": "2020-02-01T00:00:00Z",
            "note": "kept",
        }
        saved = rt.add_annotated("Atlas uses PostgreSQL.", SCOPE, metadata)
        point = rt.store.get(saved["id"], SCOPE)
        assert point.payload["metadata"]["project"] == "Atlas"
        assert point.payload["metadata"]["note"] == "kept"
        assert point.payload["schema_version"] == 1
        assert validity(metadata, "2019-12-31T00:00:00Z") == "future"
        assert validity(metadata, "2020-06-01T00:00:00Z") == "current"
        assert validity(metadata, "2021-01-01T00:00:00Z") == "expired"
        assert validity({}, "2021-01-01T00:00:00Z") == "current"
    finally:
        rt.store.close()
        rt.ledger.close()


@pytest.mark.parametrize(
    "metadata",
    [
        "text",
        {"valid_from": ""},
        {"valid_from": "2021-01-01"},
        {"valid_from": "2021-01-01T00:00:00Z", "valid_until": "2020-01-01T00:00:00Z"},
        {"confidence": True},
        {"confidence": float("nan")},
        {"confidence": 10**1000},
        {"confidence": 1.5},
        {"project": ""},
        {"supersedes": " "},
        {"source_type": "administrator"},
    ],
)
def test_invalid_annotations_are_rejected(metadata):
    """Invalid optional annotations fail before any memory is stored."""
    with pytest.raises(ValueError):
        validate_metadata(metadata)


def test_lifecycle_time_guards_fail_closed_on_unknown_timestamps():
    """Unknown record ages block automatic replacement, and bad session times are ignored."""
    assert newer(None, "2020-01-01T00:00:00Z") is False
    assert newer({"text": "Atlas"}, "2020-01-01T00:00:00Z") is False
    assert newer({"updated_at": "not-a-time"}, "2020-01-01T00:00:00Z") is True
    assert newer({"updated_at": "2021-01-01T00:00:00Z"}, "2020-01-01T00:00:00Z") is True

    class Ledger:
        """Return a configured session start without opening storage."""

        def __init__(self, start):
            """Store the session start returned to the guard."""
            self.start = start

        def session_start(self, session_id):
            """Return the configured session start."""
            return self.start

    assert transcript_time(Ledger(None), "s", "2020-01-01T00:00:00Z") is None
    assert transcript_time(Ledger("2020-01-01T00:00:00Z"), "s", None) is None
    assert transcript_time(Ledger("bad"), "s", "2020-01-01T00:00:00Z") is None
    assert (
        transcript_time(Ledger("2020-01-01T00:00:00Z"), "s", "2020-02-01T00:00:00Z")
        == "2020-01-01T00:00:00Z"
    )
    metadata = replacement_metadata(
        {"metadata": {"conflicts_with": "abc", "project": "Atlas", "confidence": 0.2}},
        "abc",
        "automatic",
        {"relation": "updates"},
    )
    assert metadata == {"project": "Atlas", "write_origin": "automatic", "relation": "updates"}
