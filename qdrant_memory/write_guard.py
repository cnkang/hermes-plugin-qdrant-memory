"""Distinguish new points from authorized replacements during durable replay."""

from .models import Scope, digest, point_id
from .shared_protocol import MARKER

# Reuse the existing operation provenance fields. Neither the Qdrant point
# identity nor the stored record format changes. Never accept these from tools.
CREATE = "runtime:add:v1"
REPLACE = "runtime:update:v1"
COLLISION = "occupied_add_rejected"


class OccupiedAddError(ValueError):
    """An explicit ADD cannot overwrite an existing point."""


class PendingWriteConflict(RuntimeError):
    """A durable operation no longer has a safe, unambiguous target."""


def _possible_legacy_add(identifier, value):
    """Recognize old unmarked creates without inferring permission from timestamps."""
    source = value.get("source")
    if not source:
        return False
    scope = Scope(value["user_id"], value.get("agent_id"))
    metadata = value.get("metadata") or {}
    if metadata.get("truncated"):
        # The point ID used the original text, which truncation discarded.
        return True
    identity = value.get("content_hash")
    if source == "builtin_memory":
        identity = [metadata.get("target"), identity]
    if point_id(scope, source, identity) == identifier:
        return True
    return (
        source in ("owner_lifecycle", MARKER)
        and point_id(scope, f"{source}:{value.get('visibility', '')}", identity) == identifier
    )


def check_upsert(store, row, value, planned):
    """Check an operation under the single writer, including retries and old plans."""
    identifier = row["point_id"]
    if (value.get("metadata") or {}).get("conflicts_with") == identifier:
        raise PendingWriteConflict("A self-linked record requires operator reconciliation")
    intent = row.get("source_id")
    if intent not in (CREATE, REPLACE) and (intent or not _possible_legacy_add(identifier, value)):
        return
    current = planned[identifier] if identifier in planned else store.read_payload(identifier)
    # A crash after an acknowledged upsert may have left the ledger pending.
    # Only an exact replay can bypass the original precondition.
    if current != value:
        if intent == REPLACE:
            if current is None or digest(current) != row["source_version"]:
                raise PendingWriteConflict("The prepared update target has changed")
        elif current is not None:
            # Pre-upgrade reversion and ADD could produce the same bytes.
            # Preserve uncertain work instead of guessing either intent.
            raise PendingWriteConflict("An occupied target requires operator reconciliation")
    planned[identifier] = value


def update_metadata(value, identifier):
    """On an authorized edit, do not propagate an older self-link."""
    metadata = dict(value.get("metadata") or {})
    if metadata.get("conflicts_with") == identifier:
        del metadata["conflicts_with"]
    return metadata
