"""Distinguish new points from authorized replacements during durable replay."""

import json

from .models import Scope, digest, point_id, scope_key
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
    if current != value and not (not intent and _builtin_refresh(current, value)):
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


def check_builtin_pair(ledger, store, row):
    """Recovery may commit the two halves of an old replacement separately."""
    event = ledger.pending_builtin(row["idempotency_key"])
    if event is None:
        return
    keys = event["operation_keys"]
    if row["action"] == "UPSERT":
        if len(keys) == 2 and ledger.row("operations", keys[0])["status"] != "COMMITTED":
            raise PendingWriteConflict("The previous mirror change was not confirmed")
        return
    from .owner_lifecycle import record_filters

    if not matches_builtin(
        store.read_payload(row["point_id"]),
        Scope(**event["scope"]),
        event["target"],
        row["content_hash"],
        record_filters(event) if event.get("source") == "owner_lifecycle" else None,
    ):
        raise PendingWriteConflict("The previous mirror has changed")
    if len(keys) == 2:
        replacement = ledger.row("operations", keys[1])
        if replacement["status"] != "PENDING":
            raise PendingWriteConflict("The paired mirror is no longer pending")
        value = json.loads(replacement["payload_json"])
        ledger.require_credential_free(value)
        check_upsert(store, replacement, value, {})
