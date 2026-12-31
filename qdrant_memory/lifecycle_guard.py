"""Protect newer memories and user deletions from delayed automatic extraction."""

from datetime import datetime

from .models import timestamp

SUPPLEMENTARY = frozenset({"session_end", "checkpoint"})
AUTOMATIC = frozenset({"turn", "session_end", "checkpoint"})

_UTC_OFFSET = "+00:00"

# These annotations describe one particular value of a fact.
VALUE_METADATA = frozenset(
    {
        "truncated",
        "conflicts_with",
        "valid_from",
        "valid_until",
        "confidence",
        "last_confirmed_at",
        "supersedes",
        "source_type",
    }
)


def supplementary(event):
    """Identify aggregate transcript extraction, including Native Owner captures."""
    return event.get("kind") in SUPPLEMENTARY


def newer(current, event_time):
    """Return whether a stored record was written after the supplied event time."""
    if not current or not event_time:
        return False
    stored = current.get("updated_at") or current.get("created_at")
    if not stored:
        return False
    try:
        left = datetime.fromisoformat(timestamp(stored).replace("Z", _UTC_OFFSET))
        right = datetime.fromisoformat(timestamp(event_time).replace("Z", _UTC_OFFSET))
    except (TypeError, ValueError, OverflowError):
        # Do not let an automatic replacement overwrite a record of unknown age.
        return True
    return left > right


def transcript_time(ledger, session_id, event_time):
    """Use the earliest known session time for aggregate transcript extraction.

    Aggregate transcripts do not identify when each statement was made. If no
    earlier session event exists, the current callback is the only known time.
    """
    start = ledger.session_start(session_id)
    if not start:
        return None
    if not event_time:
        return None
    try:
        left = datetime.fromisoformat(timestamp(start).replace("Z", _UTC_OFFSET))
        right = datetime.fromisoformat(timestamp(event_time).replace("Z", _UTC_OFFSET))
    except (TypeError, ValueError, OverflowError):
        return None
    return start if left < right else event_time


def event_transcript_time(ledger, event):
    """Resolve and cache one supplementary event's transcript boundary."""
    if "transcript_start" not in event:
        event["transcript_start"] = transcript_time(
            ledger, event.get("session_id"), event.get("created_at")
        )
    return event["transcript_start"]


def replacement_metadata(old, identifier, kind, relation):
    """Preserve record-level metadata while discarding annotations of the old value."""
    previous = old.get("metadata") or {}
    metadata = {key: value for key, value in previous.items() if key not in VALUE_METADATA}
    metadata.update({"write_origin": kind, **relation})
    if metadata.get("conflicts_with") == identifier:
        del metadata["conflicts_with"]
    return metadata
