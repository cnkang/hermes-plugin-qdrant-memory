"""Optional validated annotations stored in the existing schema-v1 metadata object."""

import math
from copy import deepcopy
from datetime import datetime

from .models import timestamp

FIELDS = frozenset(
    {
        "valid_from",
        "valid_until",
        "supersedes",
        "source_type",
        "confidence",
        "project",
        "last_confirmed_at",
    }
)
SOURCE_TYPES = frozenset({"user", "assistant", "tool", "document", "import", "unknown"})


def _instant(value):
    """Parse a timestamp string and reject values without an explicit time zone."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Memory metadata timestamps must be strings")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Memory metadata timestamps require a time zone")
    return datetime.fromisoformat(timestamp(value).replace("Z", "+00:00"))


def validate_metadata(metadata):
    """Validate recognized optional annotations and preserve all other metadata."""
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")
    result = deepcopy(metadata)
    for key in ("valid_from", "valid_until", "last_confirmed_at"):
        if key in result and result[key] is not None:
            _instant(result[key])
            result[key] = timestamp(result[key])
    if result.get("valid_from") is not None and result.get("valid_until") is not None:
        if _instant(result["valid_from"]) >= _instant(result["valid_until"]):
            raise ValueError("valid_until must be later than valid_from")
    if "confidence" in result and result["confidence"] is not None:
        value = result["confidence"]
        try:
            valid = (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
                and 0 <= value <= 1
            )
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("confidence must be between zero and one")
    for key in ("project", "supersedes"):
        if key in result and result[key] is not None:
            if not isinstance(result[key], str) or not result[key].strip():
                raise ValueError(f"{key} must be a nonempty string")
    if "source_type" in result and result["source_type"] is not None:
        if not isinstance(result["source_type"], str) or result["source_type"] not in SOURCE_TYPES:
            raise ValueError("Invalid source_type")
    return result


def validity(metadata, at):
    """Describe temporal validity without changing storage or recall behavior.

    Missing bounds leave that side unbounded. The end bound is exclusive.
    """
    checked = validate_metadata(metadata)
    instant = _instant(at)
    if checked.get("valid_from") is not None and instant < _instant(checked["valid_from"]):
        return "future"
    if checked.get("valid_until") is not None and instant >= _instant(checked["valid_until"]):
        return "expired"
    return "current"
