"""Readable offline diagnostics from local settings and an existing ledger."""

import inspect
import json
import os
import re
import sqlite3
import stat
import sys
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .config import (
    DEFAULTS,
    embedding_config,
    ledger_namespace,
    validated_settings,
)
from .credential_detector import contains_credential
from .health import _entry, _open_settings, offline_report

_LIMIT = 1024 * 1024
_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    OSError,
    RuntimeError,
    OverflowError,
    sqlite3.Error,
)
_STATES = ("PENDING", "COMMITTED", "FAILED", "QUARANTINED", "SUPERSEDED", "DISCARDED", "CANCELLED")
_CONFIG_FILENAME = "config.yaml"


def _read(path):
    """Read a bounded regular file without following a final symlink."""
    entry = _entry(path)
    if not stat.S_ISREG(entry.st_mode) or entry.st_size > _LIMIT:
        raise ValueError("Unsupported diagnostic file")
    with os.fdopen(_open_settings(path), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(opened, entry):
            raise ValueError("Diagnostic file changed")
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("Diagnostic file too large")
    return data.decode("utf-8-sig")


def _label(value):
    """Return a short printable configuration label or a redaction marker."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 128
        or not value.isprintable()
        or contains_credential(value)
        or "://" in value
    ):
        return "[redacted]"
    return value


def _timestamp(value):
    """Parse a stored timestamp into a UTC-normalized datetime."""
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _profile(home, standalone):
    """Identify a profile without printing its absolute path."""
    if standalone:
        return _label(home.name)
    if home.parent.name == "profiles":
        return _label(home.name)
    if home.name == ".hermes":
        return "default"
    return _label(home.name)


def _yaml(path):
    """Parse a bounded Hermes YAML file using the host parser."""
    from hermes_yaml import safe_load

    value = safe_load(_read(path))
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Invalid host configuration")
    return value


def _resolve_backend_unavailable():
    """Return ConfigBackendUnavailable when the host defines it, else None."""
    exc_type = getattr(
        sys.modules.get("hermes_cli.config_backend"), "ConfigBackendUnavailable", None
    )
    if isinstance(exc_type, type) and issubclass(exc_type, BaseException):
        return exc_type
    return None


def _read_user_memory_config(home, ignored):
    """Read the user's profile config YAML, returning None when unreadable via symlink."""
    if ignored:
        return {}
    path = home / _CONFIG_FILENAME
    try:
        # Hermes supports linking its own configuration to a dotfiles repository.
        if path.is_symlink():
            path = path.resolve(strict=True)
        return _yaml(path)
    except FileNotFoundError:
        if (home / _CONFIG_FILENAME).is_symlink():
            return None
        return {}


def _read_managed_memory_config():
    """Load managed Hermes scope configuration without logging private contents."""
    from hermes_cli.managed_scope import get_managed_dir, load_managed_config

    if "strict" in inspect.signature(load_managed_config).parameters:
        # Strict loading raises instead of logging parser errors that contain config text.
        return load_managed_config(strict=True)
    # Historical loaders log parser errors, so parse their managed file directly.
    managed_dir = get_managed_dir()
    if managed_dir is None:
        return {}
    managed_path = Path(managed_dir) / _CONFIG_FILENAME
    if managed_path.exists():
        return _yaml(managed_path.resolve(strict=True))
    return {}


def _classify_provider(provider, is_core_memory_provider):
    """Classify the resolved Hermes memory provider value."""
    if isinstance(provider, str) and "${" in provider:
        return "unknown"
    if provider == "qdrant-memory":
        return "selected"
    if provider is None or (isinstance(provider, str) and is_core_memory_provider(provider)):
        return "builtin_only"
    return "other_provider"


def _config_backend_state():
    """Return (ignored, backend_unavailable_tuple), or (None, unavailable) if non-file/unavailable."""
    try:
        from hermes_cli.config_backend import (
            FileBackend,
            get_config_backend,
            user_config_ignored,
        )
    except ModuleNotFoundError as exc:
        if exc.name != "hermes_cli.config_backend":
            raise
        # Historical hosts read the profile's local configuration file.
        return os.environ.get("HERMES_IGNORE_USER_CONFIG") == "1", ()
    # An unavailable Hermes configuration backend raises a SystemExit subclass.
    exc_type = _resolve_backend_unavailable()
    unavailable = () if exc_type is None else (exc_type,)
    try:
        if not isinstance(get_config_backend(), FileBackend):
            return None, unavailable
        return user_config_ignored(), unavailable
    except unavailable:
        return None, unavailable


def _selection(home, standalone):
    """Determine whether the selected Hermes profile enables this provider."""
    if standalone:
        return "not_applicable"
    backend_unavailable = ()
    try:
        from agent.memory_provider import is_core_memory_provider

        ignored, backend_unavailable = _config_backend_state()
        if ignored is None:
            return "unknown"
        config = _read_user_memory_config(home, ignored)
        if config is None:
            return "unknown"
        memory = config.get("memory") or {}
        if not isinstance(memory, dict):
            return "unknown"
        provider = memory.get("provider")
        managed = _read_managed_memory_config()
        managed_memory = managed.get("memory") if isinstance(managed, dict) else None
        if isinstance(managed_memory, dict) and "provider" in managed_memory:
            provider = managed_memory["provider"]
        return _classify_provider(provider, is_core_memory_provider)
    except backend_unavailable:
        return "unknown"
    except Exception:
        # Host parser errors vary by version; never echo configuration contents.
        return "unknown"


def _regular_or_missing(path):
    """Reject symbolic links and special files beside the ledger."""
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(entry.st_mode):
        raise ValueError("Unsupported ledger file")
    return (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)


@contextmanager
def _ledger(home):
    """Open an existing ledger read-only, avoiding new SQLite sidecar files."""
    directory = home / "qdrant-memory"
    path = directory / "state.db"
    if directory.is_symlink():
        raise ValueError("Unsupported ledger directory")
    before = _regular_or_missing(path)
    if before is None:
        yield None
        return
    wal = Path(str(path) + "-wal")
    shm = Path(str(path) + "-shm")
    wal_state = _regular_or_missing(wal)
    shm_state = _regular_or_missing(shm)
    immutable = wal_state is None
    if not immutable and shm_state is None:
        # A normal read-only connection would create shared-memory state.
        raise ValueError("Ledger WAL cannot be inspected without creating sidecar files")
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA query_only=ON")
        deadline = time.monotonic() + 2
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        db.execute("BEGIN")
        yield db
    if immutable:
        after = (
            _regular_or_missing(path),
            _regular_or_missing(wal),
        )
        if after != (before, None):
            raise ValueError("Ledger changed during inspection")


def _error_type(value):
    """Extract only a bounded exception class name from a stored failure."""
    try:
        parsed = json.loads(value)
        name = parsed.get("type") if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return "unknown"
    if isinstance(name, str) and re.fullmatch(r"[A-Za-z]\w{0,79}", name, re.ASCII):
        return name
    return "unknown"


def _count_table_states(db, query, namespace):
    """Aggregate row counts per known status for one ledger table."""
    counts = {}
    for status, count in db.execute(query, (namespace,)):
        key = status if status in _STATES else "OTHER"
        counts[key] = counts.get(key, 0) + count
    return counts


def _latest_committed_write(db, namespace):
    """Return the latest committed operation timestamp in ISO format, if any."""
    latest = None
    for (value,) in db.execute(
        "SELECT committed_at FROM operations WHERE collection=? AND status='COMMITTED' "
        "AND committed_at IS NOT NULL",
        (namespace,),
    ):
        normalized = _timestamp(value)
        if latest is None or normalized > latest:
            latest = normalized
    return latest.isoformat() if latest is not None else None


def _other_destinations_exist(db, namespace, tables):
    """Report whether this ledger holds records for any other destination namespace."""
    other_queries = [
        "SELECT 1 FROM events WHERE collection<>? LIMIT 1",
        "SELECT 1 FROM operations WHERE collection<>? LIMIT 1",
    ]
    optional = (
        (
            "shared_requests_v1",
            "SELECT 1 FROM shared_requests_v1 WHERE collection<>? AND done=0 LIMIT 1",
        ),
        (
            "owner_events_v1",
            "SELECT 1 FROM owner_events_v1 WHERE collection<>? AND event_json!='{}' LIMIT 1",
        ),
        ("qdrant_reset_intents", "SELECT 1 FROM qdrant_reset_intents WHERE collection<>? LIMIT 1"),
        ("qdrant_scope_deletes", "SELECT 1 FROM qdrant_scope_deletes WHERE collection<>? LIMIT 1"),
    )
    for table, query in optional:
        if table in tables:
            other_queries.append(query)
    return any(db.execute(query, (namespace,)).fetchone() for query in other_queries)


def _ledger_report(db, namespace):
    """Aggregate destination-specific metadata without reading memory payloads."""
    result = {
        "state": "available",
        "events": _count_table_states(
            db, "SELECT status,COUNT(*) FROM events WHERE collection=? GROUP BY status", namespace
        ),
        "operations": _count_table_states(
            db,
            "SELECT status,COUNT(*) FROM operations WHERE collection=? GROUP BY status",
            namespace,
        ),
        "last_committed_write": _latest_committed_write(db, namespace),
        "retrying": db.execute(
            """SELECT
               (SELECT COUNT(*) FROM events WHERE collection=? AND status='PENDING'
                    AND last_error IS NOT NULL)
             + (SELECT COUNT(*) FROM operations WHERE collection=? AND status='PENDING'
                    AND last_error IS NOT NULL)""",
            (namespace, namespace),
        ).fetchone()[0],
    }
    failures = {
        _error_type(value)
        for (value,) in db.execute(
            """SELECT last_error FROM events WHERE collection=?
                    AND status IN ('PENDING','FAILED','QUARANTINED') AND last_error IS NOT NULL
               UNION
               SELECT last_error FROM operations WHERE collection=?
                    AND status IN ('PENDING','FAILED','QUARANTINED') AND last_error IS NOT NULL""",
            (namespace, namespace),
        )
    }
    result["outstanding_error_types"] = sorted(failures)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result["pending_recovery"] = [
        name
        for table, name, query in (
            (
                "qdrant_reset_intents",
                "reset",
                "SELECT 1 FROM qdrant_reset_intents WHERE collection=? LIMIT 1",
            ),
            (
                "qdrant_scope_deletes",
                "scoped_deletion",
                "SELECT 1 FROM qdrant_scope_deletes WHERE collection=? LIMIT 1",
            ),
        )
        if table in tables and db.execute(query, (namespace,)).fetchone()
    ]
    from .shared_state import pending_shared

    result["pending_shared"] = pending_shared(db, namespace)
    result["other_destinations_recorded"] = _other_destinations_exist(db, namespace, tables)
    return result


def _embedded_collection(cfg):
    """Inspect embedded collection metadata without opening or locking Qdrant."""
    q = cfg["qdrant"]
    if q["mode"] != "embedded":
        return {"state": "not_checked", "fingerprint": "not_checked"}
    try:
        meta = json.loads(_read(Path(q["path"]) / "meta.json"))
        collections = meta["collections"]
        if not isinstance(collections, dict):
            raise ValueError("Invalid collection metadata")
        collection = collections.get(q["collection"])
        if collection is None:
            return {"state": "missing", "fingerprint": "not_checked"}
        dense = collection["vectors"]["dense"]
        emb = embedding_config(cfg)
        matches = dense["size"] == emb["dimensions"] and dense["distance"] == emb["distance"]
        return {
            "state": "present" if matches else "incompatible",
            "fingerprint": "not_checked",
        }
    except FileNotFoundError:
        return {"state": "missing", "fingerprint": "not_checked"}
    except _ERRORS:
        return {"state": "unknown", "fingerprint": "not_checked"}


def _add(findings, code, message):
    """Append a fixed diagnostic explanation and next step."""
    findings.append({"code": code, "message": message})


def _record_selection_finding(findings, selection):
    """Add a provider-selection finding when Qdrant Memory is inactive or unknown."""
    if selection in {"builtin_only", "other_provider"}:
        _add(
            findings,
            "provider_not_selected",
            "This profile does not select Qdrant Memory. Check hermes memory status; "
            "switch providers only if you intend to change the active memory provider.",
        )
    elif selection == "unknown":
        _add(
            findings,
            "provider_selection_unknown",
            "Could not determine the selected provider. Run hermes memory status.",
        )


def _populate_local_details(home, cfg, details, findings):
    """Inspect local collection metadata and read-only ledger state."""
    from copy import deepcopy

    cfg = deepcopy(cfg)
    q = cfg["qdrant"]
    emb = embedding_config(cfg)
    details["configuration"] = {
        "storage_mode": q["mode"],
        "collection": _label(q["collection"]),
        "extraction_mode": cfg["llm"]["mode"],
        "embedding_provider": emb["provider"],
        "embedding_model": _label(emb["model"]),
        "embedding_dimensions": emb["dimensions"],
    }
    storage = Path(q.get("path") or "qdrant-memory/qdrant").expanduser()
    q["path"] = str((storage if storage.is_absolute() else home / storage).resolve())
    details["collection"] = _embedded_collection(cfg)
    if q["mode"] != "embedded" and not q.get("url"):
        details["ledger"] = {"state": "destination_unresolved"}
        _add(
            findings,
            "destination_unresolved",
            "The remote endpoint comes from a secret reference or the server default. "
            "This offline check did not resolve it; use doctor to check the destination.",
        )
        return
    namespace = ledger_namespace(cfg)
    try:
        with _ledger(home) as db:
            details["ledger"] = (
                {"state": "missing"} if db is None else _ledger_report(db, namespace)
            )
    except _ERRORS:
        details["ledger"] = {"state": "unavailable"}


def _apply_detailed_status(result, findings):
    """Update top-level status and next step from collected diagnostic findings."""
    blocking = {"recovery_required", "collection_incompatible", "ledger_unavailable"}
    if any(f["code"] in blocking for f in findings):
        result.update(ok=False, status="blocked")
    elif (
        any(f["code"] != "other_destinations" for f in findings)
        and result["status"] == "configured"
    ):
        result["status"] = "degraded"
    if findings:
        result["next_step"] = findings[0]["message"]


def detailed_report(home, *, config_loader=None):
    """Extend offline health with local configuration, queue and recovery evidence."""
    home = Path(home)
    standalone = config_loader is not None
    captured = {}
    result = offline_report(home, config_loader=config_loader, _capture=captured)
    result["mode"] = "offline_detailed"
    findings = []
    details = {
        "profile": _profile(home, standalone),
        "provider_selection": _selection(home, standalone),
        "collection": {"state": "not_checked", "fingerprint": "not_checked"},
        "ledger": {"state": "not_checked"},
        "last_effective_recall": "not_recorded",
        "findings": findings,
    }
    result["details"] = details
    _record_selection_finding(findings, details["provider_selection"])
    if not result["ok"]:
        _add(findings, "settings_invalid", result["next_step"])
        return result

    cfg = captured.get("cfg")
    if cfg is None and result.get("reason") == "implicit_defaults":
        from .standalone import STANDALONE_DEFAULTS

        cfg = validated_settings({}, defaults=STANDALONE_DEFAULTS if standalone else DEFAULTS)
    if cfg is None:
        _add(findings, "settings_unavailable", result["next_step"])
        return result

    try:
        _populate_local_details(home, cfg, details, findings)
    except _ERRORS:
        _add(
            findings,
            "local_inspection_failed",
            "Some local diagnostic information could not be read. Confirm the selected profile.",
        )

    _explain(details)
    _apply_detailed_status(result, findings)
    return result


def _explain(details):
    """Translate observed local evidence into actionable explanations."""
    findings = details["findings"]
    collection = details["collection"]["state"]
    ledger = details["ledger"]
    if ledger.get("pending_recovery"):
        _add(
            findings,
            "recovery_required",
            "An interrupted reset or scoped deletion is pending. Follow the recovery "
            "instructions in docs/troubleshooting.md and preserve the ledger.",
        )
    if collection == "incompatible":
        _add(
            findings,
            "collection_incompatible",
            "The embedded collection dimensions or distance differ from the configured "
            "embedding. Restore the previous embedding settings or migrate explicitly.",
        )
    elif collection == "missing":
        _add(
            findings,
            "collection_missing",
            "No embedded collection was found for this configuration. Confirm the profile "
            "and collection before initializing a new store.",
        )
    state = ledger["state"]
    if state == "unavailable":
        _add(
            findings,
            "ledger_unavailable",
            "The ledger could not be read consistently. Retry after active work finishes; "
            "do not delete or recreate the ledger.",
        )
    elif state == "missing":
        _add(
            findings,
            "ledger_missing",
            "No local ledger exists yet. Confirm the profile and start a Hermes session "
            "with Qdrant Memory selected.",
        )
    if state != "available":
        return
    shared = ledger.get("pending_shared", {})
    if any(shared.values()):
        _add(
            findings,
            "shared_work_pending",
            f"{shared.get('shared_requests', 0)} shared request(s) and "
            f"{shared.get('owner_receipts', 0)} Owner receipt(s) are unresolved. "
            "Check the Shared Owner; restarting it recovers interrupted shared work.",
        )
    events, operations = ledger["events"], ledger["operations"]
    pending_events = events.get("PENDING", 0)
    pending_writes = operations.get("PENDING", 0)
    if pending_events:
        _add(
            findings,
            "extraction_pending",
            f"{pending_events} conversation event(s) await processing. Recent facts may "
            "not be available for recall until extraction finishes.",
        )
    if pending_writes:
        _add(
            findings,
            "writes_pending",
            f"{pending_writes} storage operation(s) await completion.",
        )
    failed = events.get("FAILED", 0) + operations.get("FAILED", 0)
    quarantined = events.get("QUARANTINED", 0) + operations.get("QUARANTINED", 0)
    if failed or quarantined:
        _add(
            findings,
            "background_failures",
            f"{failed} failed and {quarantined} quarantined item(s). Check the embedding "
            "and storage services before using retry; preserve the ledger.",
        )
    if ledger.get("retrying"):
        _add(
            findings,
            "background_retrying",
            "Some pending work recorded an error and is waiting for another attempt.",
        )
    if ledger.get("other_destinations_recorded"):
        _add(
            findings,
            "other_destinations",
            "This profile's ledger also contains work for another collection or destination. "
            "If expected memories are missing, confirm the current collection and storage settings.",
        )
    if not operations.get("COMMITTED", 0) and not pending_events and not pending_writes:
        _add(
            findings,
            "no_recorded_writes",
            "No committed writes are recorded for this destination. Memories may still exist "
            "if another client wrote them; otherwise check that automatic extraction is enabled.",
        )


def render(result):
    """Render a detailed offline report as plain text."""
    details = result["details"]
    lines = [
        f"Qdrant Memory {result['runtime_version']} - offline health: {result['status']}",
        f"Profile: {details['profile']}",
        f"Provider selection: {details['provider_selection']}",
    ]
    cfg = details.get("configuration")
    if cfg:
        lines.extend(
            [
                f"Storage: {cfg['storage_mode']} (collection: {cfg['collection']})",
                f"Embedding: {cfg['embedding_provider']} / {cfg['embedding_model']} "
                f"({cfg['embedding_dimensions']} dimensions)",
                f"Extraction: {cfg['extraction_mode']}",
            ]
        )
    collection = details["collection"]
    lines.append(
        f"Collection: {collection['state']}; embedding fingerprint: "
        f"{collection['fingerprint']} (use doctor for a connected check)"
    )
    ledger = details["ledger"]
    lines.append(f"Ledger: {ledger['state']}")
    if ledger["state"] == "available":
        events, operations = ledger["events"], ledger["operations"]
        lines.extend(
            [
                f"Last committed write: {ledger['last_committed_write'] or 'none recorded'}",
                f"Pending: {events.get('PENDING', 0)} event(s), "
                f"{operations.get('PENDING', 0)} storage operation(s)",
                f"Failed: {events.get('FAILED', 0) + operations.get('FAILED', 0)}; "
                f"quarantined: {events.get('QUARANTINED', 0) + operations.get('QUARANTINED', 0)}",
            ]
        )
        cancelled = events.get("CANCELLED", 0) + operations.get("CANCELLED", 0)
        if cancelled:
            lines.append(f"Cancelled: {cancelled}")
        shared = ledger.get("pending_shared", {})
        if any(shared.values()):
            lines.append(
                f"Pending shared: {shared.get('shared_requests', 0)} shared request(s), "
                f"{shared.get('owner_receipts', 0)} Owner receipt(s)"
            )
        if ledger["outstanding_error_types"]:
            lines.append("Outstanding errors: " + ", ".join(ledger["outstanding_error_types"]))
        if ledger["pending_recovery"]:
            lines.append("Pending recovery: " + ", ".join(ledger["pending_recovery"]))
    lines.append("Last effective recall: not recorded persistently")
    if details["findings"]:
        lines.append("")
        lines.append("Findings:")
        lines.extend(f"- {item['message']}" for item in details["findings"])
    else:
        lines.append("")
        lines.append(result["next_step"])
    return "\n".join(lines)
