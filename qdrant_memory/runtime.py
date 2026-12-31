"""Serialized durable mutation engine, shared by provider and migration CLI."""

import json
import time
from itertools import islice
from threading import RLock

from .admission import enabled
from .credential_detector import CREDENTIAL_REJECTED, CredentialContentError, contains_credential
from .dedupe import decide, decide_explicit
from .event_quarantine import EventQuarantined, ExtractionStageError, extraction_reason
from .lifecycle_guard import (
    AUTOMATIC,
    event_transcript_time,
    newer,
    replacement_metadata,
    supplementary,
)
from .models import (
    PayloadLimitError,
    Scope,
    content_hash,
    digest,
    enforce_limits,
    limit_text,
    now,
    payload,
    point_id,
    scope_key,
)
from .progress import report
from .retry import run_with_retry
from .write_guard import (
    COLLISION,
    CREATE,
    REPLACE,
    OccupiedAddError,
    PendingWriteConflict,
    check_builtin_pair,
    check_upsert,
    matches_builtin,
    previous_hashes,
)

# Ask the caller to read the stored point only after every cache is undeliverable.
_NEEDS_POINT = object()


class CaptureRevoked(PermissionError):
    """Signal that an automatic capture no longer has an active grant."""


class CaptureReconciliationRequired(PendingWriteConflict):
    """Retain an Owner capture operation that requires operator reconciliation."""


class WorkDeferred(RuntimeError):
    """Signal that durable pending work must be replayed by the next owner."""


class Runtime:
    """Serialize durable mutations shared by lifecycle hooks, tools and migration."""

    def __init__(self, cfg, store, ledger, extractor=None, stop_requested=None):
        """Bind dependencies and one reentrant mutation lock."""
        self.cfg, self.store, self.ledger, self.extractor = cfg, store, ledger, extractor
        self.capture_authorizer = None
        from .admission import validate_settings
        from .extraction import Extractor

        validate_settings(cfg)
        if isinstance(extractor, Extractor):
            extractor.clarified_instructions = (
                cfg.get("extraction", {}).get("instructions", "default") == "clarified"
            )
        self.lock = RLock()
        self.decisions = {"ADD": 0, "UPDATE": 0, "SKIP": 0}
        self.store.metrics = ledger
        self.stop_requested = stop_requested or (lambda: False)
        # Destination epoch. A scoped write does not move it. It moves when a
        # write cannot be attributed to explicit user/agent scopes, which
        # rejects every in-process recall cache. Scope counters are replaced
        # as a whole so a lock-free reader never observes a resized dict.
        self.mutation_revision = 0
        self._scope_revisions = {}
        # In-process only. These hints are not part of the durable operation
        # identity and are dropped on process start.
        self._operation_scopes = {}
        self._unscoped_operations = set()
        # Set before a stored-point read and cleared only after the fence is
        # published. Lock-free delivery treats it as fail-closed.
        self._recall_hold = False

    def recall_fence(self, scope):
        """Return one scope's delivery fence, or None when the scope is unnamed.

        The fence is the destination epoch, the exact ``(user_id, agent_id)``
        pair, and that pair's revision. Readers may call this without
        ``Runtime.lock``. A None result must not be treated as a valid cache.
        A stored-point attribution still in progress also returns None, so a
        slow read cannot leave the pre-delete text deliverable.
        """
        if self._recall_hold:
            return None
        key = scope_key(scope)
        if key is None:
            return None
        revisions = self._scope_revisions
        return (self.mutation_revision, key, revisions.get(key, 0))

    def _note_operation_scope(self, key, value, scope):
        """Remember a prepared scope without changing the durable operation.

        The ledger payload remains the operation identity. A hint is kept for
        deletes. Upsert payloads carry their own scope. A hint that disagrees
        with a payload scope is marked unattributable so commit fails closed.
        ``Runtime.lock`` guards this map; commit reads it under that lock.
        """
        parsed = scope_key(value) if isinstance(value, dict) else None
        hinted = scope_key(scope) if scope is not None else None
        if parsed is not None and hinted is not None and parsed != hinted:
            self._unscoped_operations.add(key)
            self._operation_scopes.pop(key, None)
            return
        if hinted is not None:
            self._operation_scopes[key] = hinted

    def _stored_scope_key(self, point_id):
        """Read a stored point's scope, or None when it cannot be established.

        Attribution failure must not skip the write. The caller invalidates
        every cache and still attempts the mutation.
        """
        reader = getattr(self.store, "read_payload", None)
        if reader is None or not point_id:
            return None
        try:
            stored = reader(point_id)
        except Exception:
            return None
        return scope_key(stored) if isinstance(stored, dict) else None

    def _operation_scope_key(self, row):
        """Resolve one operation without reading Qdrant.

        Returns a scope key, None when attribution must fail closed, or
        ``_NEEDS_POINT`` when only the stored point can name the scope.
        Delete payload identity fields are ignored. A complete scope written
        into a delete body must not move some other scope's revision.
        """
        op_key = row["idempotency_key"]
        if op_key in self._unscoped_operations:
            return None
        try:
            value = json.loads(row["payload_json"] or "{}")
        except ValueError:
            return None
        if not isinstance(value, dict):
            return None
        hinted = self._operation_scopes.get(op_key)
        if row.get("action") == "DELETE":
            return hinted if hinted is not None else _NEEDS_POINT
        # A partial identity must not fall through to another point's scope.
        if "user_id" in value or "agent_id" in value:
            parsed = scope_key(value)
            if parsed is None or (hinted is not None and hinted != parsed):
                return None
            return parsed
        if hinted is not None:
            return hinted
        return _NEEDS_POINT

    def _fence_recall(self, group):
        """Invalidate recall for this group before its remote write.

        Every named scope moves one revision. One unknown scope moves the
        destination epoch instead, so every cached scope misses. The bump is
        before the write, including when the acknowledgement is then lost.
        A stored-point read is preceded by a delivery hold so a slow retrieve
        cannot be overtaken by a cache hit.
        """
        resolved = [self._operation_scope_key(row) for row in group]
        held = False
        if any(key is _NEEDS_POINT for key in resolved):
            self._recall_hold = True
            held = True
        try:
            keys = []
            for row, key in zip(group, resolved, strict=True):
                if key is _NEEDS_POINT:
                    key = self._stored_scope_key(row.get("point_id"))
                if key is None:
                    self.mutation_revision += 1
                    return
                keys.append(key)
            revisions = dict(self._scope_revisions)
            for key in set(keys):
                revisions[key] = revisions.get(key, 0) + 1
            self._scope_revisions = revisions
        finally:
            if held:
                self._recall_hold = False

    def _drop_operation_scope(self, key):
        """Forget an in-process scope hint after the operation is acknowledged."""
        self._operation_scopes.pop(key, None)
        self._unscoped_operations.discard(key)

    def check_active(self):
        """Defer another service phase after the owner's drain deadline."""
        if self.stop_requested():
            raise WorkDeferred("Durable work deferred for restart recovery")

    def operation(
        self,
        identifier,
        action,
        value,
        source_id="",
        source_version="",
        generation="",
        *,
        scope=None,
    ):
        """Prepare a size-checked mutation before any service write.

        ``scope`` is an in-process attribution hint for deletes. It is not
        part of the durable payload or the idempotency key.
        """
        if action == "DELETE" and not source_version:
            source_version = now()
        if action != "DELETE":
            self.ledger.require_credential_free(value)
            value = enforce_limits(value, self.cfg["limits"])
        preparing = getattr(self, "_preparing_event", None)
        explicit = preparing is None and (
            action == "DELETE" or value.get("source") in ("owner_lifecycle", "builtin_memory")
        )
        binding = {}
        if preparing:
            binding["event_id"] = preparing
        elif explicit:
            binding["explicit"] = True
        key = self.ledger.enqueue_operation(
            identifier, action, value, source_id, source_version, generation, **binding
        )
        self._note_operation_scope(key, value, scope)
        return key

    def commit(self, keys, progress=None):
        """Commit pending keys in insertion order and bounded action-preserving batches."""
        with self.lock:
            # Keys are lightweight; never retain every payload in a large import.
            total = (
                self.ledger.count_pending_operations(keys)
                if progress is not None and hasattr(keys, "__len__")
                else None
            )
            size = int(self.cfg["write"]["batch_size"])
            report(progress, "Embedding and writing pending records", 0, total)
            iterator = iter(keys)
            completed = 0
            # Preserve operation order, including delete followed by re-add.
            while key_batch := list(islice(iterator, size)):
                self.check_active()
                group = [
                    row
                    for key in key_batch
                    if (row := self.ledger.row("operations", key)) and row["status"] == "PENDING"
                ]
                if not group:
                    continue
                self._commit_group(group)
                completed += len(group)
                report(progress, "Embedding and writing pending records", completed, total)

    def _commit_group(self, rows):
        # Mixed action groups are split without reordering.
        """Split contiguous action groups without reordering delete/re-add operations."""
        start = 0
        while start < len(rows):
            action = rows[start]["action"]
            end = start + 1
            while end < len(rows) and rows[end]["action"] == action:
                end += 1
            group = rows[start:end]
            self._commit_action(action, group)
            start = end

    def _automatic_event_for_upsert(self, row, value):
        """Return the automatic extraction event bound to an upsert row, if any."""
        if row.get("source_id") not in (CREATE, REPLACE):
            return None
        metadata = value.get("metadata") or {}
        if isinstance(metadata, dict) and metadata.get("write_origin") in AUTOMATIC:
            return self.ledger.automatic_event_for_operation(row["idempotency_key"])
        return None

    def _ensure_transcript_start(self, row, automatic_event, transcript_times):
        """Cache and persist the transcript boundary for a supplementary event."""
        if not supplementary(automatic_event) or "transcript_start" in automatic_event:
            return
        cache_key = (automatic_event.get("session_id"), automatic_event.get("created_at"))
        if cache_key not in transcript_times:
            transcript_times[cache_key] = event_transcript_time(self.ledger, automatic_event)
        automatic_event["transcript_start"] = transcript_times[cache_key]
        event_key = self.ledger.bound_event_id(row["idempotency_key"])
        if event_key:
            self.ledger.prepare_event(event_key, automatic_event)

    def _stale_upsert_related(self, row, value, scope, current):
        """Resolve the existing record that a pending automatic upsert would replace or conflict with."""
        if row.get("source_id") == REPLACE:
            if current is not None and scope_key(current) == scope_key(scope):
                return current
            return None
        if row.get("source_id") == CREATE:
            conflict_id = (value.get("metadata") or {}).get("conflicts_with")
            conflict = self.store.get(conflict_id, scope) if conflict_id else None
            return conflict.payload if conflict else None
        return None

    def _upsert_fence_status(self, row, transcript_times):
        """Classify whether one pending upsert is delete-fenced or stale."""
        value = json.loads(row["payload_json"])
        scope = Scope(value["user_id"], value.get("agent_id"))
        # Migration preserves source timestamps; its ledger insertion time
        # records admission. Event payloads retain the original event age.
        admitted_at = (
            row.get("created_at")
            if (row.get("source_id") or "").startswith("mem0:")
            else value.get("updated_at")
        )
        automatic_event = self._automatic_event_for_upsert(row, value)
        current = None
        applied = False
        if automatic_event is not None:
            self._ensure_transcript_start(row, automatic_event, transcript_times)
            current = self.store.read_payload(row["point_id"])
            applied = current == value
            if supplementary(automatic_event) and not applied:
                admitted_at = event_transcript_time(self.ledger, automatic_event)
        fenced = self.ledger.is_delete_fenced(
            row["point_id"],
            scope,
            admitted_at,
            row.get("content_hash") or value.get("content_hash"),
        )
        stale = False
        if automatic_event is not None and not applied and not fenced:
            related = self._stale_upsert_related(row, value, scope, current)
            if related is not None:
                stale = self._stale_candidate(automatic_event, related)
        return fenced, stale

    def _fenced_upsert_group(self, group):
        """Drop and supersede operations that a later delete already fenced."""
        active_group = []
        transcript_times = {}
        for row in group:
            fenced, stale = self._upsert_fence_status(row, transcript_times)
            if fenced or stale:
                if stale:
                    self.ledger.increment("stale_extraction_rejected")
                self.ledger.finish("operations", row["idempotency_key"], "SUPERSEDED")
                # SUPERSEDED ends the in-process hint lifetime. Leaving it would
                # retain one entry per fenced upsert for the process lifetime.
                self._drop_operation_scope(row["idempotency_key"])
            else:
                active_group.append(row)
        return active_group

    def _apply_group(self, action, group):
        """Apply a batch and record throughput after successful upsert."""
        self.check_active()
        started = time.monotonic()
        if action == "DELETE":
            for row in group:
                check_builtin_pair(self.ledger, self.store, row)
            self.store.delete([r["point_id"] for r in group])
            return
        planned = {}
        records = []
        for row in group:
            value = json.loads(row["payload_json"])
            if value.get("source") == "builtin_memory":
                check_builtin_pair(self.ledger, self.store, row)
            check_upsert(self.store, row, value, planned)
            records.append((row["point_id"], value))
        self.store.upsert(records)
        self.ledger.measure(
            "upsert_points_per_second", len(group) / max(time.monotonic() - started, 1e-9)
        )

    def _record_group_failures(self, group, exc):
        """Record one sanitized failure per affected pending operation and attempt."""
        if isinstance(exc, WorkDeferred):
            return
        for row in group:
            current = self.ledger.row("operations", row["idempotency_key"])
            if current and current["status"] != "PENDING":
                continue
            self.ledger.failure("operations", row["idempotency_key"], exc)

    def _fail_group_terminally(self, group, exc):
        """Close pending operations in a group that exhausted its retry budget."""
        for row in group:
            current = self.ledger.row("operations", row["idempotency_key"])
            if current and current["status"] != "PENDING":
                continue
            self.ledger.failure(
                "operations", row["idempotency_key"], exc, terminal=True, count_attempt=False
            )

    def _is_unattributed_owner_op(self, action, row, value):
        """Check whether an Owner operation lacks its authorizing capture event."""
        if action == "UPSERT":
            return self._unattributed_owner_write(row, value)
        return action == "DELETE" and self._unattributed_legacy_delete(row)

    def _handle_unattributed_owner_op(self, action, row, value, reconciliation):
        """Acknowledge an already-applied unattributed write or hold it for reconciliation."""
        current = self.store.read_payload(row["point_id"])
        if action == "UPSERT" and current == value:
            self.ledger.finish("operations", row["idempotency_key"])
            self._drop_operation_scope(row["idempotency_key"])
            return
        error = CaptureReconciliationRequired(
            "Owner capture has no authorizing event; operator reconciliation required"
        )
        self.ledger.failure("operations", row["idempotency_key"], error, terminal=True)
        self._drop_operation_scope(row["idempotency_key"])
        reconciliation.append(error)

    def _handle_revoked_capture_op(self, action, row, value, event, reconciliation):
        """Acknowledge, hold, or supersede an operation whose capture grant was revoked."""
        current = self.store.read_payload(row["point_id"])
        # Acknowledge an already applied write without performing another mutation.
        already_applied = action == "UPSERT" and current == value
        if (
            action == "DELETE"
            and event.get("kind") == "builtin"
            and event.get("action") == "replace"
            and current is None
        ):
            # The old mirror is already absent. Preserve this fact so the
            # replacement half is retained for reconciliation if necessary.
            already_applied = True
        if already_applied:
            self.ledger.finish("operations", row["idempotency_key"])
        elif action == "UPSERT" and self._partial_mirror_replacement(event, row):
            error = CaptureReconciliationRequired(
                "Capture grant revoked after removing the previous mirror; "
                "operator reconciliation required"
            )
            self.ledger.failure("operations", row["idempotency_key"], error, terminal=True)
            self.ledger.increment("capture_partial_replacement_revoked")
            reconciliation.append(error)
        else:
            self.ledger.finish("operations", row["idempotency_key"], "SUPERSEDED")
            self.ledger.increment("capture_grant_revoked")
        self._drop_operation_scope(row["idempotency_key"])

    def _authorized_group(self, action, group):
        """Supersede unapplied Owner captures whose grants are no longer active."""
        if self.capture_authorizer is None:
            return group
        active = []
        reconciliation = []
        for row in group:
            value = json.loads(row["payload_json"])
            event = None
            if action == "DELETE" or value.get("source") in ("owner_lifecycle", "builtin_memory"):
                event = self.ledger.capture_event_for_operation(row["idempotency_key"])
            if event is None and self._is_unattributed_owner_op(action, row, value):
                self._handle_unattributed_owner_op(action, row, value, reconciliation)
            elif event is not None and self._capture_denied(event):
                self._handle_revoked_capture_op(action, row, value, event, reconciliation)
            else:
                active.append(row)
        self._capture_reconciliation = getattr(self, "_capture_reconciliation", [])
        self._capture_reconciliation.extend(reconciliation)
        return active

    def _unattributed_owner_write(self, row, value):
        """Identify an Owner capture write that cannot be tied to its authorizing event."""
        if row.get("source_id") not in (CREATE, REPLACE):
            return False
        metadata = value.get("metadata") or {}
        owner_write = value.get("source") == "owner_lifecycle" or (
            value.get("source") == "builtin_memory"
            and value.get("shared_protocol") is not None
            and isinstance(metadata, dict)
            and metadata.get("write_origin") == "on_memory_write"
        )
        if not owner_write:
            return False
        key = row["idempotency_key"]
        if self.ledger.operation_is_explicit(key):
            return False
        return not self.ledger.legacy_explicit_shared_operation(key)

    def _unattributed_legacy_delete(self, row):
        """Hold a deletion when its authorizing event is missing or terminal."""
        key = row["idempotency_key"]
        if self.ledger.bound_event_id(key) is not None:
            return True
        if not self.ledger.operation_is_legacy(key):
            return False
        if self.ledger.operation_is_explicit(key) or self.ledger.legacy_explicit_shared_operation(
            key
        ):
            return False
        current = self.store.read_payload(row["point_id"])
        return bool(
            current
            and (
                current.get("shared_protocol") is not None
                or current.get("source") == "owner_lifecycle"
            )
        )

    @staticmethod
    def _previous_mirror_hash(event):
        """Return the content hash of the mirror replaced by a builtin event."""
        metadata = event.get("metadata") or {}
        previous_hash = metadata.get("previous_content_hash")
        if previous_hash:
            return previous_hash
        previous_content = metadata.get("previous_content")
        return content_hash(previous_content) if previous_content is not None else None

    def _previous_delete_settled(self, event, previous_id):
        """Check whether the previous mirror's DELETE already completed or vanished."""
        for key in event.get("operation_keys") or []:
            previous = self.ledger.row("operations", key)
            if previous and previous["action"] == "DELETE" and previous["point_id"] == previous_id:
                if previous["status"] == "COMMITTED":
                    return True
                if previous["status"] == "SUPERSEDED":
                    return self.store.read_payload(previous_id) is None
                return False
        # An unlinked event may have lost its in-memory operation list after a crash.
        # If the previous mirror is absent, retain the replacement for reconciliation.
        return self.store.read_payload(previous_id) is None

    def _partial_mirror_replacement(self, event, row):
        """Return whether a revoked mirror replacement already removed its previous record."""
        if event.get("kind") != "builtin" or event.get("action") != "replace":
            return False
        previous_hash = self._previous_mirror_hash(event)
        if not previous_hash:
            return False
        scope = Scope(**event["scope"])
        previous_id = point_id(scope, "builtin_memory", [event["target"], previous_hash])
        if previous_id == row["point_id"]:
            return False
        return self._previous_delete_settled(event, previous_id)

    def _commit_action(self, action, group):
        """Retry one homogeneous action group and acknowledge it after confirmation."""
        if action == "UPSERT":
            for row in group:
                # A pre-upgrade plan may contain text the new admission rule rejects.
                # Leave it pending for operator reconciliation instead of rewriting it.
                self.ledger.require_credential_free(json.loads(row["payload_json"]))
        # Fence before payload-shape checks. A missing user_id raises while
        # filtering superseded upserts; that must not skip invalidation.
        # Named scopes move alone. An unattributable operation moves the epoch.
        self._fence_recall(group)
        if action == "UPSERT":
            group = self._fenced_upsert_group(group)
            if not group:
                return
        active = list(group)
        self._capture_reconciliation = []

        def apply_authorized():
            """Recheck capture grants immediately before each write attempt."""
            active[:] = self._authorized_group(action, active)
            if active:
                self._apply_group(action, active)

        try:
            run_with_retry(
                apply_authorized,
                self.cfg["write"],
                lambda exc: self._record_group_failures(active, exc),
            )
        except WorkDeferred:
            raise
        except Exception as exc:
            self._fail_group_terminally(group, exc)
            raise
        for row in active:
            # Qdrant wait=True must succeed before replayable ledger work is acknowledged.
            self.ledger.finish("operations", row["idempotency_key"])
            self._drop_operation_scope(row["idempotency_key"])
        reconciliation = self._capture_reconciliation
        self._capture_reconciliation = []
        if reconciliation:
            raise reconciliation[0]

    def recover(self):
        """Replay work independently so one failure does not block the backlog."""
        failures = 0
        operation_upper = self.ledger.high_watermark("operations")
        event_upper = self.ledger.high_watermark("events")
        for operation in self.ledger.iter_rows("operations", upper=operation_upper):
            if self.stop_requested():
                return failures
            try:
                self.commit([operation["idempotency_key"]])
            except Exception:
                failures += 1
        for event in self.ledger.iter_rows("events", upper=event_upper):
            if self.stop_requested():
                return failures
            try:
                self.process_event(event["event_id"])
            except EventQuarantined:
                # Retained for an operator; it holds no plan and blocks nothing.
                continue
            except Exception:
                failures += 1
        return failures

    def add_annotated(self, text, scope, metadata, session_id=""):
        """Save an explicit fact with validated optional annotations in existing metadata."""
        from .memory_metadata import validate_metadata

        return self.add(text, scope, session_id=session_id, metadata=validate_metadata(metadata))

    def add(self, text, scope, source="manual_tool", session_id="", **fields):
        """Save an explicit scoped fact with deterministic exact-text deduplication."""
        with self.lock:
            self.ledger.require_credential_free(text)
            action, identifier, relation = decide_explicit(text, scope, self.store)
            if action == "SKIP":
                self._count_decision(action)
                return {"action": action, "id": identifier}
            identifier = identifier or point_id(scope, source, content_hash(text))
            metadata = {**fields.pop("metadata", {}), **relation}
            old = self.store.read_payload(identifier)
            if old is not None:
                # A truncated duplicate can miss the full-text hash lookup.
                if scope_key(old) == scope_key(scope) and old.get("content_hash") == content_hash(
                    limit_text(text, self.cfg["limits"])
                ):
                    self._count_decision("SKIP")
                    return {"action": "SKIP", "id": identifier}
                self.ledger.increment(COLLISION)
                raise OccupiedAddError(
                    "ADD cannot replace an edited memory; use an exact-ID update"
                )
            value = payload(
                text,
                scope,
                source,
                session_id,
                metadata=metadata,
                **fields,
            )
            key = self.operation(identifier, "UPSERT", value, source_id=CREATE)
            self.commit([key])
            self._count_decision(action)
            return {"action": action, "id": identifier}

    def process_event(self, key):
        """Resume extraction/preparation/commit phases for one durable event."""
        with self.lock:
            row = self.ledger.row("events", key)
            if not row or row["status"] != "PENDING":
                return
            event = json.loads(row["payload_json"])
            event.setdefault("event_id", key)
            event.setdefault("created_at", row["created_at"])
            try:
                self.ledger.require_credential_free(event)
                if "operation_keys" not in event:
                    try:
                        self._require_capture(event)
                        self._preparing_event = key
                        try:
                            keys = self._prepare(event)
                        finally:
                            self._preparing_event = None
                    except CaptureRevoked:
                        self._cancel_revoked_event(key, event)
                        return
                    event["operation_keys"] = keys
                    self.ledger.prepare_event(key, event)
                self.commit(event["operation_keys"])
                statuses = [
                    self.ledger.row("operations", k)["status"] for k in event["operation_keys"]
                ]
                if any(s not in {"COMMITTED", "SUPERSEDED"} for s in statuses):
                    raise RuntimeError("Event has uncommitted operations")
                self.ledger.finish("events", key)
            except WorkDeferred:
                raise
            except CredentialContentError as exc:
                if event.get("source") == "native_owner_unadmitted":
                    # Reauthorization retains this raw row for reconciliation.
                    return
                self.ledger.failure("events", key, exc, terminal=True)
                raise
            except ExtractionStageError as exc:
                if not exc.deterministic:
                    # A transient outage keeps the existing fail-closed recovery gate.
                    self.ledger.failure("events", key, exc.original, terminal=True)
                    raise exc.original
                # Retain the raw event and its reason; no plan exists to reconcile.
                self.ledger.quarantine("events", key, exc)
                raise EventQuarantined(key, exc.reason) from exc
            except Exception as exc:
                self.ledger.failure("events", key, exc, terminal=True)
                raise

    def _capture_denied(self, event):
        """Check current authorization for an Owner-captured event."""
        return bool(
            event
            and event.get("source") == "owner_lifecycle"
            and self.capture_authorizer is not None
            and not self.capture_authorizer(event)
        )

    def _require_capture(self, event):
        """Stop preparation when the captured grant is no longer active."""
        if self._capture_denied(event):
            raise CaptureRevoked()

    def _cancel_revoked_event(self, key, event):
        """Cancel revoked capture and discard any unapplied operations it prepared."""
        self.ledger.increment("capture_grant_revoked")
        self.ledger.finish("events", key, "CANCELLED")

    def _prepare(self, event):
        """Persist extraction candidates and prepare scoped event operations."""
        self.check_active()
        if event.get("source") == "native_owner_unadmitted":
            raise PermissionError("Unadmitted Native event requires explicit authorized retry")
        scope = Scope(**event["scope"])
        if event["kind"] == "builtin":
            return self._prepare_builtin(event, scope)
        if event["kind"] == "checkpoint" and not event["extract"]:
            return []
        if "candidates" not in event:
            self._extract_candidates(event)
        self._require_capture(event)
        if supplementary(event) and "transcript_start" not in event:
            event_transcript_time(self.ledger, event)
            # Persist before creating operations so recovery uses the same boundary.
            self.ledger.prepare_event(event["event_id"], event)
        return self._prepare_candidates(event, scope)

    def _extract_candidates(self, event):
        """Extract and durably retain candidates before dedupe or remote writes."""
        started = time.monotonic()
        try:
            event["candidates"] = run_with_retry(
                lambda: self.extractor.extract(event), self.cfg["write"]
            )
        except WorkDeferred:
            raise
        except Exception as exc:
            # Nothing is persisted yet, so this event cannot poison a write plan.
            raise ExtractionStageError(extraction_reason(exc), exc) from exc
        self.ledger.measure("extract_llm_latency_ms", (time.monotonic() - started) * 1000)
        admitted = []
        for candidate in event["candidates"]:
            if contains_credential(candidate):
                self.ledger.increment(CREDENTIAL_REJECTED)
            else:
                admitted.append(candidate)
        event["candidates"] = admitted
        # Persist extraction before dedupe or remote writes.
        self.ledger.prepare_event(event["event_id"], event)

    def _event_filters(self, event):
        """Restrict Owner lifecycle dedupe to records admitted under its authority."""
        if event.get("source") != "owner_lifecycle":
            return None
        from .owner_lifecycle import record_filters

        return record_filters(event)

    def _decide_candidate(self, event, scope, candidate, filters):
        """Dedupe one candidate, including any Owner authority boundary filters."""
        return decide(
            candidate["text"],
            scope,
            self.store,
            self.extractor,
            self.cfg["dedupe"],
            **({"filters": filters} if filters else {}),
            **({"guarded": True} if enabled(self.cfg) else {}),
            **(
                {"replacement_context": event.get("user", "")}
                if candidate.get("replacement_intent") is True
                else {}
            ),
        )

    def _candidate_source(self, event):
        """Include Owner visibility in the point identity a candidate starts from."""
        source = event["source"]
        if source != "owner_lifecycle":
            return source
        # Visibility is part of the shared identity: a later policy generation
        # must not reuse the previous generation's point ID.
        authority = event.get("owner_authority") or {}
        return f"{source}:{authority.get('visibility', '')}"

    def _count_decision(self, action):
        """Count one dedupe decision in process and in the durable ledger."""
        self.decisions[action] += 1
        self.ledger.increment(action)

    def _skip_owner_record(self):
        """Count a candidate that falls outside its authority's record boundary."""
        self.ledger.increment("owner_record_boundary_skip")
        self.decisions["SKIP"] += 1
        self.ledger.increment("SKIP")

    def _skip_owner_payload(self):
        """Record a candidate rejected by the Owner's size policy."""
        self.ledger.increment("owner_payload_limit_rejected")
        self._count_decision("SKIP")

    def _apply_record_fields(self, event, old, identifier, value):
        """Add authoritative Owner record fields, skipping foreign boundaries."""
        from .owner_lifecycle import record_fields

        try:
            value.update(record_fields(event, old, identifier))
        except PermissionError:
            # A record outside this authority's boundary is not this event's
            # target; skip it rather than latching the Owner-wide interlock.
            self._skip_owner_record()
            return False
        return True

    def _reject_candidate(self, event, index, reason):
        """Record a content-free admission reason and count the skipped candidate."""
        from .admission import REASONS

        decisions = event.setdefault("admission_rejections", [])
        decision = {"index": index, "reason": reason, "explanation": REASONS[reason]}
        if decision not in decisions:
            decisions.append(decision)
        self.ledger.increment("admission_" + reason)
        self._count_decision("SKIP")

    def _guarded_candidate(self, event, candidate, accepted):
        """Apply optional admission rules and return a candidate or a rejection reason."""
        from .admission import correction_supported, equivalent, rejection_reason

        reason = rejection_reason(event, candidate)
        if reason:
            return None, reason
        text = candidate["text"]
        if any(equivalent(text, previous) for previous in accepted):
            return None, "duplicate"
        result = dict(candidate)
        if result.get("replacement_intent") is True and not correction_supported(event, result):
            # Preserve the fact for ordinary conflict review without authorizing replacement.
            result["replacement_intent"] = False
            self.ledger.increment("admission_correction_intent_removed")
        return result, None

    def _candidate_target_state(self, event, scope, action, identifier, relation, candidate_hash):
        """Validate fences, collisions, and staleness; return (allowed, old_record)."""
        fence_time = (
            event_transcript_time(self.ledger, event)
            if supplementary(event)
            else event.get("created_at")
        )
        if self.ledger.is_delete_fenced(identifier, scope, fence_time, candidate_hash):
            self._count_decision(action)
            return False, None
        if action == "ADD" and (
            relation.get("conflicts_with") == identifier
            or self.store.read_payload(identifier) is not None
        ):
            # A correction preserves the original ID. A later non-replacing
            # mention is neither permission to undo it nor a second fact.
            self.ledger.increment(COLLISION)
            self._count_decision("SKIP")
            return False, None
        old = self.store.get(identifier, scope) if action == "UPDATE" else None
        if action == "UPDATE" and old is None:
            self._count_decision("SKIP")
            return False, None
        related = old.payload if old else None
        if action == "ADD" and relation.get("conflicts_with"):
            conflict = self.store.get(relation["conflicts_with"], scope)
            related = conflict.payload if conflict else None
        if related is not None and self._stale_candidate(event, related):
            self.ledger.increment("stale_extraction_rejected")
            self._count_decision("SKIP")
            return False, None
        return True, old

    def _candidate_plan(self, event, scope, candidate, filters):
        """Authorize a candidate before preparing any durable operation."""
        owner_event = event.get("source") == "owner_lifecycle"
        if owner_event:
            limit_text(candidate["text"], self.cfg["limits"])
        action, identifier, relation = self._decide_candidate(event, scope, candidate, filters)
        if action == "SKIP":
            if relation.get("admission_duplicate"):
                self._reject_candidate(event, self._admission_index, "duplicate")
            else:
                self._count_decision(action)
            return None
        candidate_hash = content_hash(candidate["text"])
        identifier = identifier or point_id(scope, self._candidate_source(event), candidate_hash)
        allowed, old = self._candidate_target_state(
            event, scope, action, identifier, relation, candidate_hash
        )
        if not allowed:
            return None
        value = payload(
            candidate["text"],
            scope,
            event["source"],
            event["session_id"],
            category=candidate.get("category"),
            importance=candidate.get("importance", 0.5),
            created_at=old.payload["created_at"] if old else event["created_at"],
            updated_at=event["created_at"],
            metadata=(
                replacement_metadata(old.payload, identifier, event["kind"], relation)
                if old
                else {"write_origin": event["kind"], **relation}
            ),
        )
        if owner_event and not self._apply_record_fields(event, old, identifier, value):
            return None
        return identifier, old, enforce_limits(value, self.cfg["limits"])

    def _stale_candidate(self, event, current):
        """Reject automatic changes based on evidence older than the current record."""
        event_time = event.get("created_at")
        if newer(current, event_time):
            return True
        if supplementary(event):
            # An aggregate transcript may repeat an earlier correction. Preserve
            # records that changed after this session began, including explicit edits.
            start = event_transcript_time(self.ledger, event)
            return start is None or newer(current, start)
        return False

    def _plan_single_candidate(self, event, scope, filters, guarded, index, candidate, accepted):
        """Return (identifier, old, value) for one candidate, or None when skipped/rejected."""
        if guarded:
            candidate, reason = self._guarded_candidate(event, candidate, accepted)
            if reason:
                self._reject_candidate(event, index, reason)
                return None
            self._admission_index = index
        try:
            return self._candidate_plan(event, scope, candidate, filters)
        except PayloadLimitError:
            if event.get("source") != "owner_lifecycle":
                raise
            self._skip_owner_payload()
            return None

    def _enqueue_one_proposal(self, identifier, choices):
        """Queue one non-ambiguous UPSERT proposal and record SKIP/ADD/UPDATE counters."""
        old, value = choices[0]
        ambiguous = any(proposal != value for _, proposal in choices[1:])
        if ambiguous:
            self.ledger.increment("ambiguous_target_rejected")
            for _ in choices:
                self._count_decision("SKIP")
            return None
        for _ in choices[1:]:
            self._count_decision("SKIP")
        key = self.operation(
            identifier,
            "UPSERT",
            value,
            source_id=REPLACE if old else CREATE,
            source_version=digest(old.payload) if old else "",
        )
        self._count_decision("UPDATE" if old else "ADD")
        return key

    def _enqueue_candidate_proposals(self, proposals):
        """Queue non-ambiguous UPSERT operations and account for skipped duplicates/conflicts."""
        keys = []
        for identifier, choices in proposals.items():
            key = self._enqueue_one_proposal(identifier, choices)
            if key is not None:
                keys.append(key)
        return keys

    def _prepare_candidates(self, event, scope):
        """Reject competing edits to a single target without losing unrelated work."""
        proposals = {}
        filters = self._event_filters(event)
        guarded = enabled(self.cfg)
        accepted = []
        if guarded:
            event.pop("admission_rejections", None)
        for index, candidate in enumerate(event["candidates"]):
            self.check_active()
            plan = self._plan_single_candidate(
                event, scope, filters, guarded, index, candidate, accepted
            )
            if plan:
                identifier, old, value = plan
                proposals.setdefault(identifier, []).append((old, value))
                if guarded:
                    accepted.append(candidate["text"])
        self._require_capture(event)
        return self._enqueue_candidate_proposals(proposals)

    def _check_previous_mirror(self, event, scope, old_id, previous_hash):
        """Do not remove a newer edit through an old builtin content reference."""
        prior = self.store.read_payload(old_id)
        metadata = event["metadata"]
        if matches_builtin(
            prior,
            scope,
            event["target"],
            metadata.get("previous_stored_hash", previous_hash),
            self._event_filters(event),
        ):
            return True
        self.ledger.increment("builtin_previous_changed")
        if prior.get("metadata", {}).get("truncated") and "previous_stored_hash" not in metadata:
            raise PendingWriteConflict("Truncated previous mirror requires reconciliation")
        return False

    def _mirror_delete(self, event, scope, old_id, previous_hash):
        """Keep the original full-content fence, even for truncated mirrors."""
        return self.operation(
            old_id,
            "DELETE",
            {"content_hash": previous_hash},
            source_id=self.ledger.delete_fence_source(scope),
            source_version=event.get("created_at", ""),
            scope=scope,
        )

    def _mirror_fenced(self, event, scope, old_id, previous_hash, identifier, new_hash):
        """Check the delete fences of both the previous and the new mirror point."""
        created_at = event.get("created_at")
        if old_id and self.ledger.is_delete_fenced(old_id, scope, created_at, previous_hash):
            return True
        return self.ledger.is_delete_fenced(identifier, scope, created_at, new_hash)

    def _foreign_destination(self, event, scope, occupant):
        """An occupied destination must already be this exact authorized mirror."""
        return occupant is not None and not matches_builtin(
            occupant,
            scope,
            event["target"],
            content_hash(limit_text(event["content"], self.cfg["limits"])),
            self._event_filters(event),
        )

    def _prepare_builtin(self, event, scope):
        """Mirror builtin changes using authoritative previous content and exact targets."""
        previous = event["metadata"].get("previous_content")
        if previous is not None:
            event["metadata"].update(previous_hashes(previous, self.cfg["limits"]))
        previous_hash = event["metadata"].get("previous_content_hash", "")
        if event["action"] in {"replace", "remove"} and not previous_hash:
            return []
        old_id = None
        if previous_hash:
            old_id = point_id(scope, "builtin_memory", [event["target"], previous_hash])
            if not self._check_previous_mirror(event, scope, old_id, previous_hash):
                return []
        if event["action"] == "remove":
            return [self._mirror_delete(event, scope, old_id, previous_hash)]
        new_hash = content_hash(event["content"])
        identifier = point_id(scope, "builtin_memory", [event["target"], new_hash])
        if self._mirror_fenced(event, scope, old_id, previous_hash, identifier, new_hash):
            return []
        old = self.store.read_payload(identifier)
        if self._foreign_destination(event, scope, old):
            # Never enqueue a paired DELETE before checking its destination.
            self.ledger.increment(COLLISION)
            return []
        value = payload(
            event["content"],
            scope,
            "builtin_memory",
            event["session_id"],
            metadata={"target": event["target"], "write_origin": "on_memory_write"},
            created_at=event["created_at"],
            updated_at=event["created_at"],
        )
        if event.get("source") == "owner_lifecycle":
            from .owner_lifecycle import record_fields

            # Builtin events name an exact mutation target, unlike extracted
            # candidates. A boundary violation must fail closed here.
            value.update(record_fields(event, self.store.get(identifier, scope), identifier))
        keys = []
        if old_id and old_id != identifier:
            # A rejected replacement must never leave an unpaired delete.
            enforce_limits(value, self.cfg["limits"])
            keys.append(self._mirror_delete(event, scope, old_id, previous_hash))
        keys.append(
            self.operation(
                identifier,
                "UPSERT",
                value,
                source_id=REPLACE if old is not None else CREATE,
                source_version=digest(old) if old is not None else "",
            )
        )
        return keys
