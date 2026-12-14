"""Distinguish new points from authorized replacements during durable replay."""

import json

from .models import Scope, content_hash, digest, limit_text, point_id, scope_key, timestamp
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


def _guarded(intent, identifier, value):
    """Marked Runtime writes and unmarked writes that may be legacy creates are checked."""
    if intent in (CREATE, REPLACE):
        return True
    return not intent and _possible_legacy_add(identifier, value)


def _check_target(row, intent, current, value):
    """Allow an exact replay, a bound replacement or a create into a free point."""
    # A crash after an acknowledged upsert may have left the ledger pending.
    # Only an exact replay can bypass the original precondition.
    if current == value or (not intent and _builtin_refresh(current, value)):
        return
    if intent == REPLACE:
        if current is None or digest(current) != row["source_version"]:
            raise PendingWriteConflict("The prepared update target has changed")
    elif current is not None:
        # Pre-upgrade reversion and ADD could produce the same bytes.
        # Preserve uncertain work instead of guessing either intent.
        raise PendingWriteConflict("An occupied target requires operator reconciliation")


def check_upsert(store, row, value, planned):
    """Check an operation under the single writer, including retries and old plans."""
    identifier = row["point_id"]
    if (value.get("metadata") or {}).get("conflicts_with") == identifier:
        raise PendingWriteConflict("A self-linked record requires operator reconciliation")
    intent = row.get("source_id")
    if not _guarded(intent, identifier, value):
        return
    current = planned[identifier] if identifier in planned else store.read_payload(identifier)
    _check_target(row, intent, current, value)
    planned[identifier] = value


def update_metadata(value, identifier):
    """On an authorized edit, do not propagate an older self-link."""
    metadata = dict(value.get("metadata") or {})
    if metadata.get("conflicts_with") == identifier:
        del metadata["conflicts_with"]
    return metadata


def _builtin_refresh(current, value):
    """A pre-upgrade mirror may refresh only its session and timestamps."""
    if not current or value.get("source") != "builtin_memory":
        return False
    times = ("created_at", "updated_at", "session_id")
    return {**current, **{key: value.get(key) for key in times}} == value


def matches_builtin(current, scope, target, expected_hash, filters):
    """Absent is safe; a present target must still be the exact authorized mirror."""
    if current is None:
        return True
    return (
        scope_key(current) == scope_key(scope)
        and current.get("source") == "builtin_memory"
        and current.get("metadata", {}).get("target") == target
        and current.get("content_hash") == expected_hash
        and all(current.get(k) == v for k, v in (filters or {}).items())
    )


def previous_hashes(text, limits):
    """Bind the full mirror ID and its bounded content without storing previous text."""
    if text is None:
        return {}
    hashes = {"previous_content_hash": content_hash(text)}
    if limits["oversize_policy"] == "truncate":
        hashes["previous_stored_hash"] = content_hash(limit_text(text, limits))
    return hashes


def unlinked_keys(ledger, event, row):
    """Correlate operations inserted before prepare_event persisted the key list.

    Only a trusted mirror pair can be reconstructed. An incomplete pair is
    retained for reconciliation, never a reason to delete either record.
    """
    metadata = event.get("metadata") or {}
    previous = metadata.get("previous_content")
    original = (
        content_hash(previous) if previous is not None else metadata.get("previous_content_hash")
    )
    if not original:
        return None
    scope = Scope(**event["scope"])
    target = event["target"]
    previous_id = point_id(scope, "builtin_memory", [target, original])
    delete = digest(
        [
            ledger.collection,
            previous_id,
            "DELETE",
            {"content_hash": original},
            ledger.delete_fence_source(scope),
            event["created_at"],
        ]
    )
    if event["action"] == "remove":
        return [delete]
    destination = point_id(scope, "builtin_memory", [target, content_hash(event["content"])])
    if previous_id == destination or row["point_id"] not in (previous_id, destination):
        return None
    # Time correlates the exact preparation, never authorizes a write.
    put = ledger.mirror_operation(destination, event["session_id"], timestamp(event["created_at"]))
    return [delete, put]


def check_builtin_pair(ledger, store, row):
    """Recovery may commit the two halves of an old replacement separately."""
    match = ledger.pending_builtin(row, unlinked_keys)
    if match is None:
        return
    event, keys = match
    try:
        _check_pair(ledger, store, row, event, keys)
    except PendingWriteConflict as exc:
        if "operation_keys" not in event:
            # Do not let the orphan's DELETE fence make the event look complete.
            ledger.failure("events", event["event_id"], exc, terminal=True)
        raise


def _check_pair(ledger, store, row, event, keys):
    """Preflight both sides before deleting the old mirror."""
    if row["action"] == "UPSERT":
        first = ledger.row("operations", keys[0]) if len(keys) == 2 else None
        if len(keys) == 2 and (not first or first["status"] != "COMMITTED"):
            raise PendingWriteConflict("The previous mirror change was not confirmed")
        return
    from .owner_lifecycle import record_filters

    if not matches_builtin(
        store.read_payload(row["point_id"]),
        Scope(**event["scope"]),
        event["target"],
        event.get("metadata", {}).get("previous_stored_hash", row["content_hash"]),
        record_filters(event) if event.get("source") == "owner_lifecycle" else None,
    ):
        raise PendingWriteConflict("The previous mirror has changed")
    if len(keys) == 2:
        replacement = ledger.row("operations", keys[1])
        if replacement is None or replacement["status"] != "PENDING":
            raise PendingWriteConflict("The paired mirror is no longer pending")
        value = json.loads(replacement["payload_json"])
        ledger.require_credential_free(value)
        check_upsert(store, replacement, value, {})
