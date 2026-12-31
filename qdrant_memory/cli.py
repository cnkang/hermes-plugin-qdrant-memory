"""Hermes CLI commands. No background workers or LLM calls in maintenance mode."""

import errno
import hashlib
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from .config import (
    active_home,
    backend_destination,
    embedding_config,
    ledger_namespace,
    load_config,
)
from .embedding import build_embedder
from .inventory import (
    ExportPublicationUnsupportedError,
    ExportTargetExistsError,
    memory_view,
    write_export,
)
from .ledger import Ledger
from .migration import (
    MigrationIncompleteError,
    MigrationSupersededError,
    migrate,
    plan,
    read_json_records,
    read_qdrant_records,
    source_client,
    source_settings,
    verify_collection,
    verify_manifest,
)
from .models import Scope
from .ownership import WriterBusyError, WriterLease
from .progress import MigrationProgress, report
from .qdrant_store import (
    IDENTITY_ID,
    CollectionCompatibilityError,
    CollectionNotInitializedError,
    QdrantStore,
    build_client,
)
from .reset import (
    ResetRecoveryRequiredError,
    ScopeDeleteIncompleteError,
    ScopeDeleteLegacyIntentError,
    ScopeDeleteRecoveryRequiredError,
    ScopeDeleteRefusedError,
    begin_destination_reset,
    begin_scope_delete,
    decode_scope_delete_record,
    finish_scope_delete,
    has_pending_reset_file,
    is_legacy_scope_delete,
    parse_scope_delete_intent,
    pending_scope_deletes,
    pending_scope_deletes_file,
    resolve_legacy_scope_delete,
    resume_destination_reset,
    scope_delete_intent,
    scope_delete_key,
)
from .retry import retryable, safe_error
from .runtime import Runtime
from .upgrade import (
    UpgradeBlockedError,
    UpgradePlanStaleError,
    UpgradeRefusedError,
    UpgradeStateError,
)


class InitializationChoiceRequiredError(ValueError):
    """Require an explicit existing-collection choice outside a terminal."""


class DeleteConfirmationRequiredError(ValueError):
    """Require explicit confirmation before deleting a whole memory scope."""


class ScopeSelectionError(ValueError):
    """Reject scope arguments that cannot identify a user-anchored scope."""


def existing_collection_action(args, collection):
    """Confirm reuse by default; clearing requires an explicit user choice."""
    action = getattr(args, "existing", None)
    if action in {"use", "clear"}:
        return action
    if not sys.stdin.isatty():
        raise InitializationChoiceRequiredError()
    print(
        f"Collection {collection!r} already exists. Use existing or clear ALL its data and rebuild? "
        "[use/clear] (default: use): ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    answer = sys.stdin.readline()
    if not answer:
        raise InitializationChoiceRequiredError()
    action = answer.strip().lower() or "use"
    if action not in {"use", "clear"}:
        raise InitializationChoiceRequiredError()
    return action


def register_cli(subparser):
    """Register maintenance and migration subcommands without starting a provider."""
    commands = subparser.add_subparsers(dest="qdrant_command", required=True)
    health = commands.add_parser(
        "health",
        help="Report local setup evidence as JSON without connecting or changing a profile",
    )
    health.add_argument(
        "--details",
        action="store_true",
        help="Include read-only provider selection, collection metadata and ledger status",
    )
    health.add_argument(
        "--text",
        action="store_true",
        help="Print a readable detailed offline health report",
    )
    health.set_defaults(func=main)
    descriptions = {
        "status": "Show local configuration and ledger presence without connecting to services",
        "init": "Initialize the memory collection or explicitly reuse an existing collection",
        "stats": "Show memory counts, ledger statistics and recorded metrics",
        "doctor": "Check embedding and storage readiness without changing stored memories",
        "verify": "Verify stored memory payloads, vectors and migration records",
        "retry": "Retry failed durable memory writes",
    }
    for name, description in descriptions.items():
        parser = commands.add_parser(name, help=description, description=description)
        parser.add_argument("--collection", help="Collection to use instead of the configured one")
        if name == "retry":
            parser.add_argument(
                "--policy",
                type=Path,
                help="Protected destination policy; required for an enrolled destination",
            )
        if name == "init":
            parser.add_argument(
                "--existing",
                choices=["use", "clear"],
                help="Existing collection: use after validation, or delete all data and rebuild",
            )
        parser.set_defaults(func=main)
    parser = commands.add_parser(
        "discard-unadmitted-event", help="Explicitly discard one never-admitted Native raw event"
    )
    parser.add_argument("--collection")
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--confirm-discard", action="store_true", required=True)
    parser.set_defaults(func=main)
    parser = commands.add_parser(
        "migrate",
        help="Migrate Mem0 memories into a target collection",
        description="Migrate Mem0 memories into a target collection",
    )
    parser.add_argument("source", choices=["mem0"])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source-json", type=Path)
    group.add_argument("--source-qdrant-collection")
    parser.add_argument("--source-config", type=Path)
    parser.add_argument("--target-collection")
    parser.add_argument(
        "--reembed", action="store_true", help="Re-embed source texts (the default)"
    )
    parser.add_argument(
        "--reuse-vectors",
        action="store_true",
        help="Reserved: not implemented in 0.1; re-embedding is required",
    )
    for flag in ("resume", "retry-failed", "dry-run", "verify"):
        parser.add_argument("--" + flag, action="store_true")
    parser.add_argument("--oversize", choices=["reject", "truncate"], default="reject")
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress migration progress on stderr"
    )
    parser.set_defaults(func=main)
    parser = commands.add_parser("list", help="List stored memories without changing them")
    parser.add_argument("--collection")
    scope_arguments(parser)
    parser.add_argument("--limit", type=int, default=200, help="Maximum memory records to return")
    parser.set_defaults(func=main)
    parser = commands.add_parser(
        "export", help="Write stored memories as portable Mem0-importable JSON"
    )
    parser.add_argument("--collection")
    scope_arguments(parser)
    parser.add_argument("--output", type=Path, required=True, help="Export file path")
    parser.add_argument("--force", action="store_true", help="Overwrite an existing export file")
    parser.set_defaults(func=main)
    parser = commands.add_parser("delete-all", help="Durably delete every memory in one scope")
    parser.add_argument("--collection")
    scope_arguments(parser)
    parser.add_argument(
        "--all-agents",
        action="store_true",
        help="Delete every agent scope of the user, including the no-agent scope",
    )
    parser.add_argument(
        "--resolve-legacy",
        choices=["single_agent", "all_agents"],
        help="Disambiguate a pre-versioned deletion intent before resuming it",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Authorize deleting every memory in the selected scope",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Report the scope count without deleting"
    )
    parser.set_defaults(func=main)
    register_upgrade(commands)
    return commands


def register_upgrade(commands):
    """Register the operator-only policy upgrade routes shared by both entries.

    The MCP server never exposes these: they take locks, write a recovery point
    and commit an effective policy, which belongs to an operator maintenance
    window rather than to a memory tool call.
    """
    parser = commands.add_parser("upgrade", help="Plan, apply, resume or inspect a policy upgrade")
    actions = parser.add_subparsers(dest="upgrade_action", required=True)
    planning = actions.add_parser("plan", help="Inspect a destination and save a plan")
    planning.add_argument("--collection")
    planning.add_argument(
        "--dry-run", action="store_true", help="Report the plan without saving it"
    )
    planning.add_argument(
        "--replace",
        action="store_true",
        help="Archive a stale or interrupted plan, keep its recovery reference and plan again",
    )
    planning.add_argument(
        "--policy",
        type=Path,
        help="Protected destination policy for an enrolled destination",
    )
    for name in ("apply", "resume"):
        help_text = (
            "Continue a saved plan only while every writer stays stopped"
            if name == "resume"
            else "Execute a saved plan inside the writer lease"
        )
        action_parser = actions.add_parser(name, help=help_text)
        action_parser.add_argument("--collection")
        action_parser.add_argument("--plan", required=True, help="Saved plan identifier")
        action_parser.add_argument(
            "--confirm-writers-isolated",
            action="store_true",
            help="Confirm every other writer of this remote destination is stopped",
        )
        action_parser.add_argument(
            "--accept-operator-backup",
            action="store_true",
            help="Confirm you hold a provider-side snapshot for this remote destination",
        )
        action_parser.add_argument(
            "--policy",
            type=Path,
            help="Protected destination policy for an enrolled destination",
        )
    status = actions.add_parser("status", help="Read the saved plan without opening storage")
    status.add_argument("--collection")
    for action in actions.choices.values():
        action.set_defaults(func=main)


def scope_arguments(parser):
    """Add optional user/agent scope selection shared by inventory commands."""
    parser.add_argument("--user", help="Memory scope user ID")
    parser.add_argument(
        "--agent",
        help="Memory scope agent ID; any string, including a literal '*', is a "
        "valid agent id. Omit to select the profile-wide (no agent) scope",
    )


def summary(manifest):
    """Return manifest metadata without per-record identifiers and hashes."""
    return {key: value for key, value in manifest.items() if key != "records"}


def local_status(cfg, home):
    """Describe local configuration without contacting external services."""
    from . import strategy

    namespace = ledger_namespace(cfg)
    policy = strategy.effective_summary(home, namespace, cfg)
    record = strategy.read(home, namespace) or {}
    return {
        "provider": "qdrant-memory",
        "mode": cfg["qdrant"]["mode"],
        "collection": cfg["qdrant"]["collection"],
        "llm_mode": cfg["llm"]["mode"],
        "embedding": {k: embedding_config(cfg)[k] for k in ("provider", "model", "dimensions")},
        "ledger_exists": (home / "qdrant-memory" / "state.db").exists(),
        "policy": {
            "status": policy["status"],
            "generation": record.get("generation"),
            "index_policy_version": (policy["effective"] or {}).get("index_policy_version"),
            "recall_policy_version": (policy["effective"] or {}).get("recall_policy_version"),
        },
    }


def migration_source(args, cfg, home):
    """Read a migration source and close its client before opening the target."""
    if args.reuse_vectors:
        raise ValueError(
            "Vector reuse is refused: Mem0 sources lack a trusted pipeline fingerprint; re-embed"
        )
    if args.source_json:
        return (
            read_json_records(args.source_json),
            "mem0-json",
            str(args.source_json.resolve()),
            hashlib.sha256(args.source_json.read_bytes()).hexdigest(),
        )
    source_q = source_settings(cfg, home, args.source_config)
    source_q["collection"] = args.source_qdrant_collection
    if source_q["collection"] == cfg["qdrant"]["collection"] and backend_destination(
        source_q
    ) == backend_destination(cfg["qdrant"]):
        raise ValueError("Source and target collections must be isolated")
    client = source_client(source_q)
    try:
        records = list(read_qdrant_records(client, args.source_qdrant_collection))
        return records, "mem0-qdrant", ledger_namespace({"qdrant": source_q}), None
    finally:
        client.close()


def verify_target(store, ledger):
    """Verify target payloads and the latest destination-specific migration manifest."""
    result = verify_collection(store)
    manifests = [m for m in ledger.manifests() if m["target_collection"] == store.collection]
    if manifests:
        result["migration"] = verify_manifest(store, manifests[-1])
        result["ok"] = result["ok"] and result["migration"]["ok"]
    return result


def diagnostic_status(store, ledger, cfg, command):
    """Report counts, ledger metrics and optional collection/index readiness."""
    result = {
        "points_count": store.count(),
        "vector_dim": store.embedder.dimensions,
        "ledger": ledger.stats(),
        "metrics": ledger.metrics(),
        "embedding_fingerprint": store.embedder.fingerprint,
    }
    if command in {"doctor", "init"}:
        result.update(_readiness(store, ledger, cfg))
    return result


def _readiness(store, ledger, cfg):
    """Report the observed policy state without changing the collection."""
    from . import strategy

    mode = cfg["qdrant"]["mode"]
    observation = strategy.observe(store.client, store.collection, mode)
    index_ok = observation["status"] in {strategy.EQUIVALENT, strategy.NOT_APPLICABLE}
    home = Path(ledger.path).parent.parent
    return {
        "hermes_contract": "MemoryProvider + scoped threads + ctx.llm",
        "embedding_probe": "OK",
        "payload_indexes": observation,
        "policy": strategy.effective_summary(home, ledger_namespace(cfg), cfg)["status"],
        "llm_mode": cfg["llm"]["mode"],
        "ok": index_ok,
    }


def execute_command(args, runtime, source, progress=None):
    """Dispatch a maintenance command using an initialized store and ledger."""
    command = args.qdrant_command
    if command == "migrate":
        records, source_type, source_identifier, checksum = source
        return summary(
            migrate(
                runtime,
                records,
                source_type,
                source_identifier,
                checksum,
                args.resume,
                args.retry_failed,
                args.verify,
                progress=progress,
            )
        )
    if command == "list":
        return inventory_list(runtime, args)
    if command == "export":
        return inventory_export(runtime, args)
    if command == "delete-all":
        return scoped_delete_all(runtime, args)
    if command == "verify":
        return verify_target(runtime.store, runtime.ledger)
    if command == "retry":
        # Raw events require trusted host LLM calls on the next provider startup.
        runtime.ledger.retry_failed()
        runtime.commit(r["idempotency_key"] for r in runtime.ledger.iter_rows("operations"))
    return diagnostic_status(runtime.store, runtime.ledger, runtime.cfg, command)


def scope_from(args):
    """Build an explicit memory scope from command arguments, if one is selected."""
    user = getattr(args, "user", None)
    agent = getattr(args, "agent", None)
    if agent is not None and not user:
        raise ScopeSelectionError("--agent requires --user; scopes are user-anchored")
    if user is None:
        return None
    return Scope(user, agent)


def inventory_list(runtime, args):
    """Return a bounded read-only inventory of stored memories and ledger backlog."""
    scope = scope_from(args)
    limit = int(args.limit)
    if limit < 1:
        raise ValueError("--limit must be at least 1")
    total = runtime.store.count(scope)
    memories = []
    for point in runtime.store.scroll(scope):
        memories.append(memory_view(point))
        if len(memories) >= limit:
            break
    operations = runtime.ledger.stats()["operations"]
    return {
        "collection": runtime.store.collection,
        "scope": scope.as_dict() if scope else None,
        "count": {
            "total": total,
            "returned": len(memories),
            "truncated": total > len(memories),
        },
        "ledger": {
            "pending_operations": operations.get("PENDING", 0),
            "failed_operations": operations.get("FAILED", 0),
        },
        "memories": memories,
    }


def inventory_export(runtime, args):
    """Stream every stored memory to a portable export accepted by migrate mem0."""
    scope = scope_from(args)
    count = write_export(
        args.output, runtime.store.collection, runtime.store.scroll(scope), force=args.force
    )
    return {
        "collection": runtime.store.collection,
        "scope": scope.as_dict() if scope else None,
        "count": count,
        "output": str(args.output),
    }


def scoped_delete_all(runtime, args):
    """Durably delete stored memories and pending work for one scope or user.

    The deletion records an explicit, versioned intent, fences every enumerated
    point and prepared write, invalidates admitted-but-unprocessed turn events
    for the scope, deletes the scope in filtered operations and clears the
    intent only after every target scope is confirmed empty. ``--all-agents``
    covers every agent scope of a user, including the no-agent scope. A literal
    agent id ``'*'`` is an ordinary single scope and never selects all agents;
    a pre-versioned intent that cannot distinguish the two is refused until
    ``--resolve-legacy`` disambiguates it.
    """
    store, ledger = runtime.store, runtime.ledger
    all_agents, agent, user, resolve_legacy = _scope_delete_arguments(args)
    pending = pending_scope_deletes(ledger)
    resumed = False
    intent_time = None
    if pending:
        user, all_agents, agent, intent_value, intent_time = _resume_scope_delete(
            ledger, pending, args, user, agent, all_agents, resolve_legacy
        )
        resumed = True
    elif resolve_legacy:
        raise ScopeSelectionError("--resolve-legacy requires a pending legacy intent")
    else:
        intent_value = _new_scope_delete_intent(user, agent, all_agents)
    _require_schema_identity(store)
    result = {
        "collection": store.collection,
        "scope": intent_value,
        "resumed": resumed,
    }
    target_agents = _agents_with_work(store, ledger, user) if all_agents else None
    if args.dry_run:
        return _dry_run_scopes(store, user, agent, target_agents, result)
    if not args.confirm:
        raise DeleteConfirmationRequiredError()
    if target_agents is None:
        target_agents = [agent]
    if intent_time is None:
        intent_time = begin_scope_delete(ledger, intent_value)
    scopes = [Scope(user, agent_key) for agent_key in target_agents]
    fenced = _fence_scope_points(store, ledger, scopes, intent_time)
    # Prepared writes whose points are not stored yet must be fenced too;
    # otherwise a later recovery could replay them and resurrect memories.
    _fence_prepared_writes(ledger, scopes, fenced, intent_time)
    fenced_total = sum(len(entries) for entries in fenced.values())
    superseded_total = _supersede_scope_events(ledger, scopes)
    deleted_total = _delete_target_scopes(store, scopes)
    finish_scope_delete(ledger, scope_delete_key(intent_value))
    result.update(
        deleted=deleted_total,
        fenced_operations=fenced_total,
        superseded_events=superseded_total,
        ok=True,
    )
    if not all_agents:
        result.update(_remaining_agent_scopes(store, user, agent))
    return result


def _scope_delete_arguments(args):
    """Read and cross-check the scope flags of one scoped deletion request."""
    all_agents = bool(getattr(args, "all_agents", False))
    agent = getattr(args, "agent", None)
    user = getattr(args, "user", None)
    resolve_legacy = getattr(args, "resolve_legacy", None)
    if all_agents and agent is not None:
        raise ScopeSelectionError("--all-agents cannot be combined with --agent")
    if resolve_legacy and (all_agents or agent is not None):
        raise ScopeSelectionError(
            "--resolve-legacy cannot be combined with --agent or --all-agents"
        )
    if resolve_legacy and getattr(args, "dry_run", False):
        raise ScopeSelectionError("--resolve-legacy cannot be combined with --dry-run")
    if agent is not None and not user:
        raise ScopeSelectionError("--agent requires --user; scopes are user-anchored")
    return all_agents, agent, user, resolve_legacy


def _new_scope_delete_intent(user, agent, all_agents):
    """Resolve the intent of a new deletion, refusing an unanchored scope."""
    if user is None:
        if all_agents:
            raise ScopeSelectionError("--all-agents requires --user; scopes are user-anchored")
        raise ScopeDeleteRefusedError()
    return scope_delete_intent(user, agent, all_agents)


def _resume_scope_delete(ledger, pending, args, user, agent, all_agents, resolve_legacy):
    """Resolve the recorded intent of a pending scoped deletion for resumption.

    Returns the effective user, all-agents flag, agent, intent and, for a
    disambiguated legacy intent, the version it was resolved at.
    """
    if len(pending) > 1:
        raise ScopeDeleteRefusedError()
    recorded = decode_scope_delete_record(pending[0])
    if is_legacy_scope_delete(recorded):
        return _resume_legacy_intent(ledger, pending[0], args, user, resolve_legacy)
    user, all_agents, agent = _recorded_scope(recorded, user, agent, all_agents)
    return user, all_agents, agent, scope_delete_intent(user, agent, all_agents), None


def _resume_legacy_intent(ledger, pending_row, args, user, resolve_legacy):
    """Disambiguate one pre-versioned intent from explicit operator flags.

    Pre-versioned intents cannot distinguish a single-agent deletion of the
    literal agent '*' from an all-agents deletion. Never guess; the operator
    disambiguates explicitly.
    """
    recorded = decode_scope_delete_record(pending_row)
    if resolve_legacy is None:
        user_value = recorded.get("user_id") if isinstance(recorded, dict) else None
        raise ScopeDeleteLegacyIntentError(user_value if isinstance(user_value, str) else "")
    _require_legacy_owner(recorded, args, user)
    all_agents, agent = _legacy_resolution(recorded, resolve_legacy)
    intent_value = scope_delete_intent(user, agent, all_agents)
    intent_time = resolve_legacy_scope_delete(ledger, pending_row["scope"], intent_value)
    return user, all_agents, agent, intent_value, intent_time


def _require_legacy_owner(recorded, args, user):
    """Require the operator to own and confirm the recorded legacy intent."""
    if not user:
        raise ScopeSelectionError("--resolve-legacy requires --user")
    if not isinstance(recorded, dict) or recorded.get("user_id") != user:
        raise ScopeDeleteRefusedError()
    if not args.confirm:
        raise DeleteConfirmationRequiredError()


def _legacy_resolution(recorded, resolve_legacy):
    """Return the ``(all_agents, agent)`` pair the operator resolved to."""
    if resolve_legacy == "all_agents":
        if recorded.get("agent_id", "*") != "*":
            # A pre-versioned record with a concrete agent is not
            # ambiguous: never widen it to an all-agents deletion.
            raise ScopeDeleteRefusedError()
        return True, None
    if "agent_id" not in recorded:
        # A pre-versioned record without an agent cannot be
        # resolved as a single-agent deletion without guessing.
        raise ScopeDeleteRefusedError()
    return False, recorded.get("agent_id")


def _recorded_scope(recorded, user, agent, all_agents):
    """Adopt the recorded scope unless explicit flags contradict it."""
    recorded_values = parse_scope_delete_intent(recorded)
    if _scope_mismatch(recorded_values, user, agent, all_agents):
        raise ScopeDeleteRefusedError()
    recorded_all, recorded_user, recorded_agent = recorded_values
    return recorded_user, recorded_all, recorded_agent


def _scope_mismatch(recorded_values, user, agent, all_agents):
    """Report whether explicit scope flags contradict a recorded intent."""
    recorded_all, recorded_user, recorded_agent = recorded_values
    if user is None and not all_agents:
        return False
    if user is not None and recorded_user != user:
        return True
    if recorded_all != all_agents:
        return True
    return user is not None and not recorded_all and recorded_agent != agent


def _require_schema_identity(store):
    """Require the trusted qdrant-memory schema identity before deleting."""
    identity = store.client.retrieve(store.collection, ids=[IDENTITY_ID], with_payload=True)
    if not identity or not identity[0].payload.get("_qdrant_memory_schema"):
        raise CollectionCompatibilityError(
            "Collection has no trusted qdrant-memory schema identity; refusing scoped deletion"
        )


def _dry_run_scopes(store, user, agent, target_agents, result):
    """Report the per-scope counts a dry run would delete, without deleting."""
    agents = target_agents if target_agents is not None else [agent]
    counts = [
        {"agent_id": agent_key, "count": store.count(Scope(user, agent_key))}
        for agent_key in agents
    ]
    result.update(
        dry_run=True,
        would_delete=sum(item["count"] for item in counts),
        scopes=counts,
    )
    return result


def _fence_scope_points(store, ledger, scopes, intent_time):
    """Fence every stored point of the target scopes and return their ids."""
    fenced = {index: set() for index in range(len(scopes))}
    for index, scope in enumerate(scopes):
        for point in store.scroll(scope):
            value = point.payload or {}
            operation_key = ledger.enqueue_operation(
                str(point.id),
                "DELETE",
                {"content_hash": value.get("content_hash", "")},
                source_id=ledger.delete_fence_source(scope),
                source_version=intent_time,
            )
            ledger.finish("operations", operation_key, "COMMITTED")
            fenced[index].add(str(point.id))
    return fenced


def _delete_target_scopes(store, scopes):
    """Delete every target scope and require each one to be empty afterwards."""
    deleted = 0
    for scope in scopes:
        before = store.count(scope)
        store.delete_scope(scope)
        if store.count(scope):
            raise ScopeDeleteIncompleteError()
        deleted += before
    return deleted


def _remaining_agent_scopes(store, user, agent):
    """Report the user's other agent scopes after a single-scope deletion."""
    others = store.scopes_for_user(user)
    others.pop(agent, None)
    return {"other_agent_scopes": others} if others else {}


def _agents_with_work(store, ledger, user):
    """Agent values with stored memories or pending/failed/quarantined work.

    ``None`` is the no-agent scope; events keep their admitted scope under the
    payload's ``scope`` key, operations carry it at the payload top level.
    """
    agents = set(store.scopes_for_user(user))
    agents.update(_pending_work_agents(ledger, user))
    return sorted(agents, key=repr)


def _pending_work_agents(ledger, user):
    """Collect agent values for pending, failed, and quarantined work."""
    agents = set()
    for status in ("PENDING", "FAILED", "QUARANTINED"):
        for table in ("operations", "events"):
            for row in ledger.iter_rows(table, status):
                scope_value = _row_scope(row, table)
                if scope_value is None or scope_value.get("user_id") != user:
                    continue
                agents.add(scope_value.get("agent_id"))
    return agents


def _row_scope(row, table):
    """Return the admitted scope carried by one ledger row, if it carries one."""
    try:
        value = json.loads(row["payload_json"] or "{}")
    except ValueError:
        return None
    scope_value = value.get("scope") if table == "events" else value
    return scope_value if isinstance(scope_value, dict) else None


def _fence_prepared_writes(ledger, scopes, fenced, intent_time):
    """Fence prepared UPSERTs for every target scope in one bounded pass.

    Per-scope rescans of pending work would cost O(scopes x rows) under
    ``--all-agents``; one pass with per-scope dedupe keeps the cost linear in
    the ledger size while the per-scope fence identity stays intact.
    """
    targets = {(scope.user_id, scope.agent_id): index for index, scope in enumerate(scopes)}
    for status in ("PENDING", "FAILED"):
        for row in ledger.iter_rows("operations", status):
            if row["action"] != "UPSERT":
                continue
            try:
                value = json.loads(row["payload_json"] or "{}")
            except ValueError:
                continue
            index = targets.get((value.get("user_id"), value.get("agent_id")))
            if index is None or row["point_id"] in fenced[index]:
                continue
            scope = scopes[index]
            operation_key = ledger.enqueue_operation(
                row["point_id"],
                "DELETE",
                {"content_hash": row["content_hash"] or value.get("content_hash", "")},
                source_id=ledger.delete_fence_source(scope),
                source_version=intent_time,
            )
            ledger.finish("operations", operation_key, "COMMITTED")
            fenced[index].add(row["point_id"])


def _supersede_scope_events(ledger, scopes):
    """Invalidate admitted-but-unprocessed turn events for the deleted scopes.

    Quarantined events are included: a later retry would otherwise requeue them
    and recreate memories in the deleted scope. Events admitted after the
    deletion are unaffected: the provider cannot
    start while the deletion intent is pending, and new events can only be
    admitted once it is cleared. One bounded pass covers every target scope.
    """
    targets = {(scope.user_id, scope.agent_id) for scope in scopes}
    superseded = 0
    for status in ("PENDING", "FAILED", "QUARANTINED"):
        for row in ledger.iter_rows("events", status):
            try:
                value = json.loads(row["payload_json"] or "{}")
            except ValueError:
                continue
            scope_value = value.get("scope")
            if not isinstance(scope_value, dict):
                continue
            if (scope_value.get("user_id"), scope_value.get("agent_id")) not in targets:
                continue
            ledger.finish("events", row["event_id"], "SUPERSEDED")
            superseded += 1
    return superseded


def _pending_intent_error(intents):
    """Return the fail-closed error for pending scoped-deletion intents.

    Pre-versioned intents are ambiguous and require explicit operator
    disambiguation; every other pending intent uses the standard resume
    guidance.
    """
    for intent in intents:
        recorded = decode_scope_delete_record(intent)
        if is_legacy_scope_delete(recorded):
            user = recorded.get("user_id") if isinstance(recorded, dict) else None
            return ScopeDeleteLegacyIntentError(user if isinstance(user, str) else "")
    return ScopeDeleteRecoveryRequiredError()


def run(args, home=None, *, config_loader=None, secret_reader=None):
    """Run maintenance, with live stderr diagnostics for migrations only."""
    if args.qdrant_command == "migrate":
        with MigrationProgress(quiet=getattr(args, "quiet", False)) as progress:
            return _run(
                args, home, progress, config_loader=config_loader, secret_reader=secret_reader
            )
    return _run(args, home, config_loader=config_loader, secret_reader=secret_reader)


def _command_config(args, home, config_loader, progress):
    """Resolve operator collection/size overrides before initializing services."""
    overrides = {}
    collection = getattr(args, "target_collection", None) or getattr(args, "collection", None)
    if collection:
        overrides["qdrant"] = {"collection": collection}
    if getattr(args, "oversize", None):
        overrides["limits"] = {"oversize_policy": args.oversize}
    report(progress, "Loading configuration")
    read_only = args.qdrant_command in {"status", "discard-unadmitted-event"} or (
        args.qdrant_command == "upgrade" and args.upgrade_action == "status"
    )
    return (config_loader or load_config)(home, overrides, resolve_secrets=not read_only)


def _migration_input(args, cfg, home, progress):
    """Read the explicitly selected operator source without opening the destination."""
    if args.qdrant_command != "migrate":
        return (None, None, None, None)
    report(progress, "Reading source")
    source = migration_source(args, cfg, home)
    report(progress, "Source loaded", len(source[0]), len(source[0]))
    return source


def _migration_preview(records, cfg, progress):
    """Validate source records while keeping dry-run destination storage untouched."""
    report(progress, "Validating source", 0, len(records))
    planned = plan(records, cfg, progress=progress)
    report(progress, "Dry run complete", len(planned), len(planned))
    return {
        "dry_run": True,
        "source_unique_count": len(planned),
        "target_collection": cfg["qdrant"]["collection"],
        "target_ids": list(planned),
    }


def _check_recovery(home, cfg, command):
    """Require the matching operator command for pending destructive intents."""
    namespace = ledger_namespace(cfg)
    pending_reset = has_pending_reset_file(home, namespace)
    if pending_reset and command != "init":
        raise ResetRecoveryRequiredError()
    pending_intents = pending_scope_deletes_file(home, namespace)
    if pending_intents and command != "delete-all":
        raise _pending_intent_error(pending_intents)
    return pending_reset


def _open_embedder(command, cfg, resources, progress, secret_reader):
    """Keep inventory/deletion independent of the embedding service."""
    if command in {"list", "export", "delete-all"}:
        return None
    report(progress, "Initializing embedding client")
    if secret_reader is None:
        embedder = build_embedder(None, cfg)
    else:
        embedder = build_embedder(None, cfg, secret_reader=secret_reader)
    if hasattr(embedder, "close"):
        resources.callback(embedder.close)
    return embedder


def _initialize_target(args, store, home, cfg, pending_reset, resources, progress):
    """Initialize or explicitly reuse/reset a target and own its destination ledger."""
    command = args.qdrant_command
    action = "create"
    ledger = None
    if command == "init" and pending_reset:
        # A prior explicit clear remains authorized until its durable intent clears.
        action = "clear"
    elif command == "init" and store.client.collection_exists(store.collection):
        action = existing_collection_action(args, store.collection)
    if command == "init" and action != "clear":
        # A plain init keeps the destination: pending receipts still require recovery.
        from .shared_state import require_no_pending_shared

        require_no_pending_shared(home, ledger_namespace(cfg))
    if action == "clear":
        ledger = Ledger(home, ledger_namespace(cfg))
        resources.callback(ledger.close)
        if not pending_reset:
            begin_destination_reset(ledger)
        resume_destination_reset(store, ledger)
    elif command in {"list", "export", "delete-all"}:
        if not store.client.collection_exists(store.collection):
            raise CollectionNotInitializedError(
                "Collection does not exist; run hermes qdrant-memory init"
            )
    else:
        report(progress, "Initializing target collection and probing embedding")
        store.initialize(create=command in {"init", "migrate"})
    if ledger is None:
        ledger = Ledger(home, ledger_namespace(cfg))
        resources.callback(ledger.close)
    return ledger, action


def _init_result(result, store, action):
    """Include payload verification in initialization readiness without hiding failures."""
    result.update(collection=store.collection, action=action)
    verification = verify_collection(store)
    result["payload_verification"] = {
        "ok": verification["ok"],
        "checked": verification["checked"],
        "invalid_count": len(verification["invalid_ids"]),
    }
    result["ok"] = result["ok"] and verification["ok"]
    if not verification["ok"]:
        result["message"] = (
            "Collection contains incompatible memory payloads or vectors. "
            "Choose another collection or explicitly clear and rebuild it."
        )


def _report_migration_result(result, progress):
    """Report incomplete or superseded migration outcomes distinctly."""
    if result["processed"] != result["source_unique_count"]:
        stage = "Migration incomplete; rerun with --resume --retry-failed"
    elif result.get("superseded"):
        stage = (
            "Migration completed with superseded records; inspect manifest before a fresh import"
        )
    else:
        stage = "Migration complete"
    report(progress, stage, result["processed"], result["source_unique_count"])


def _destination_policy(args):
    """Load the operator's protected binding for one explicit maintenance pass.

    Only an explicit policy can admit an enrolled destination. Absence keeps the
    original fail-closed behavior, so this cannot become an implicit bypass.
    """
    path = getattr(args, "policy", None)
    if path is None:
        return None
    from .shared_security import private_entry
    from .shared_service import load_policy_document
    from .standalone import _operator_path

    resolved = _operator_path(path, reject_symlinks=True)
    private_entry(resolved)
    policy = load_policy_document(resolved)
    if not isinstance(policy.get("destination"), dict):
        raise ValueError("The provided policy has no protected destination binding")
    return policy["destination"]


def _health_report(args, home, config_loader):
    """Return the detailed or offline health report for the health command."""
    if getattr(args, "details", False) or getattr(args, "text", False):
        from .diagnostics import detailed_report

        return detailed_report(home, config_loader=config_loader)
    from .health import offline_report

    return offline_report(home, config_loader=config_loader)


def _run_discard_event(args, home, cfg, resources):
    """Discard an unadmitted event under the caller's writer lease."""
    if not (home / "qdrant-memory" / "state.db").is_file():
        raise FileNotFoundError("No existing Native admission ledger")
    ledger = Ledger(home, ledger_namespace(cfg))
    resources.callback(ledger.close)
    return ledger.discard_unadmitted_event(args.event_id)


def _acquire_writer_lease(command, args, home, cfg, resources, progress):
    """Acquire the destination writer lease for mutating commands."""
    if command not in {"init", "migrate", "retry", "delete-all", "discard-unadmitted-event"}:
        return
    report(progress, "Acquiring writer lock")
    lease = WriterLease.for_config(
        home,
        cfg,
        destination_policy=_destination_policy(args) if command == "retry" else None,
    )
    resources.callback(lease.close)


def _run(args, home=None, progress=None, *, config_loader=None, secret_reader=None):
    """Run maintenance with validated settings and reverse-order resource cleanup.

    Dry runs validate records without opening a target collection or ledger.
    Configuration, service and verification errors propagate to the CLI boundary.
    """
    home = Path(home or active_home()).expanduser().absolute()
    command = args.qdrant_command
    if command == "health":
        return _health_report(args, home, config_loader)
    if command == "discard-unadmitted-event" and not getattr(args, "confirm_discard", False):
        raise ValueError("Explicit --confirm-discard is required")
    cfg = _command_config(args, home, config_loader, progress)
    if command == "status":
        return local_status(cfg, home)
    if command == "upgrade":
        from .upgrade import describe

        return describe(home, cfg, args)
    source = _migration_input(args, cfg, home, progress)
    if command == "migrate" and args.dry_run:
        return _migration_preview(source[0], cfg, progress)
    pending_reset = _check_recovery(home, cfg, command)
    with ExitStack() as resources:
        _acquire_writer_lease(command, args, home, cfg, resources, progress)
        if command == "discard-unadmitted-event":
            return _run_discard_event(args, home, cfg, resources)
        if command in {"migrate", "delete-all"}:
            from .shared_state import require_no_pending_shared

            require_no_pending_shared(home, ledger_namespace(cfg))
        embedder = _open_embedder(command, cfg, resources, progress, secret_reader)
        report(progress, "Connecting to target")
        store = QdrantStore(build_client(cfg), cfg, embedder)
        resources.callback(store.close)
        ledger, action = _initialize_target(
            args, store, home, cfg, pending_reset, resources, progress
        )
        result = execute_command(args, Runtime(cfg, store, ledger), source, progress)
        if command == "init":
            _init_result(result, store, action)
        report(progress, "Closing resources")
    if command == "migrate":
        _report_migration_result(result, progress)
    return result


def _is_closed_pipe(exc):
    """Return whether a stdout write failed because the downstream pipe closed."""
    return isinstance(exc, BrokenPipeError) or (
        os.name == "nt" and isinstance(exc, OSError) and exc.errno == errno.EINVAL
    )


def _silence_stdout():
    """Prevent Python's final stdout flush from failing on a closed pipe."""
    try:
        stdout_fd = sys.stdout.fileno()
    except (AttributeError, OSError, ValueError):
        return
    descriptor = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(descriptor, stdout_fd)
    finally:
        os.close(descriptor)


def print_json(value, *, indent=None):
    """Handle a downstream reader closing stdout without a shutdown traceback."""
    try:
        print(json.dumps(value, ensure_ascii=False, indent=indent), flush=True)
        return True
    except OSError as exc:
        if not _is_closed_pipe(exc):
            raise
        _silence_stdout()
        return False


def main(args):
    """Print a JSON result and return a nonzero exit code on sanitized failures."""
    try:
        result = run(args)
        if args.qdrant_command == "health" and getattr(args, "text", False):
            from .diagnostics import render

            try:
                print(render(result), flush=True)
            except OSError as exc:
                if not _is_closed_pipe(exc):
                    raise
                _silence_stdout()
                return 1
            return 0 if result.get("ok", True) else 1
        if not print_json(result, indent=2):
            return 1
        return 0 if result.get("ok", True) else 1
    except Exception as exc:
        error = safe_error(exc)
        error.update(_error_detail(exc, args.qdrant_command))
        print_json({"error": error})
        return 1


_EXCEPTION_TEXT = object()

_ERROR_DETAILS = (
    (
        MigrationSupersededError,
        "migration_superseded",
        "Later user intent superseded migration records. Inspect the manifest. "
        "Resuming this migration will not restore deleted memories. Only start a new "
        "migration without --resume if you explicitly intend to import them again.",
    ),
    (
        MigrationIncompleteError,
        "migration_incomplete",
        "Migration incomplete; rerun with --resume --retry-failed. Recover "
        "failed work before reviewing any superseded conflict.",
    ),
    (
        WriterBusyError,
        "writer_busy",
        "Another Hermes session or gateway owns the writer lock for this "
        "profile and collection. Stop that runtime before init, migrate or retry, "
        "then rerun the command. For an existing remote collection, doctor, stats "
        "and verify can check readiness while the writer is running.",
    ),
    (
        CollectionNotInitializedError,
        "collection_not_initialized",
        "Collection does not exist. Run hermes qdrant-memory init first.",
    ),
    (
        ResetRecoveryRequiredError,
        "reset_recovery_required",
        "Rerun hermes qdrant-memory init before using this destination.",
    ),
    (
        DeleteConfirmationRequiredError,
        "delete_confirmation_required",
        "Refusing to delete without explicit confirmation. Rerun "
        "delete-all with --confirm to delete the selected scope, or with "
        "--dry-run to preview its count.",
    ),
    (ScopeSelectionError, "scope_selection_error", _EXCEPTION_TEXT),
    (
        ScopeDeleteRecoveryRequiredError,
        "scope_delete_recovery_required",
        "An interrupted scoped deletion is pending. Rerun hermes "
        "qdrant-memory delete-all with --confirm to resume it before using "
        "this destination.",
    ),
    (
        ScopeDeleteLegacyIntentError,
        "scope_delete_legacy_intent",
        "A pre-versioned scoped-deletion intent is pending; its recorded form cannot "
        "distinguish a single-agent deletion of agent '*' from an all-agents deletion, "
        "so automatic recovery is refused. Rerun delete-all with --resolve-legacy to "
        "resolve it explicitly.",
    ),
    (
        ScopeDeleteRefusedError,
        "scope_delete_refused",
        "Scoped deletion refused. A pending scoped deletion must be "
        "resumed with its recorded scope (one at a time), and --user is "
        "required for a new scoped deletion.",
    ),
    (
        ScopeDeleteIncompleteError,
        "scope_delete_incomplete",
        "Scoped deletion incomplete: the scope still contains points. "
        "The durable intent remains; rerun delete-all --confirm to resume it.",
    ),
    (
        ExportTargetExistsError,
        "export_target_exists",
        "Export target already exists; pass --force to overwrite it.",
    ),
    (
        ExportPublicationUnsupportedError,
        "export_publication_unsupported",
        "The export target cannot be written with the atomic no-clobber "
        "guarantee (hard links unavailable or the target is not writable). "
        "Pass --force to write without that guarantee, or choose another target.",
    ),
    (
        InitializationChoiceRequiredError,
        "existing_collection_choice_required",
        "Choose use or clear. For noninteractive init, pass --existing use "
        "or --existing clear (deletes all collection data).",
    ),
    (
        CollectionCompatibilityError,
        "collection_incompatible",
        "Collection is incompatible: a named dense vector with matching "
        "dimensions, distance and a trusted embedding fingerprint is required. "
        "Choose a different collection, or explicitly clear and rebuild with "
        "hermes qdrant-memory init --existing clear (deletes all collection data).",
    ),
    (UpgradeStateError, "upgrade_state", _EXCEPTION_TEXT),
    (UpgradePlanStaleError, "upgrade_plan_stale", _EXCEPTION_TEXT),
    (UpgradeRefusedError, "upgrade_refused", _EXCEPTION_TEXT),
    (UpgradeBlockedError, "upgrade_blocked", _EXCEPTION_TEXT),
)


def _service_from_traceback(exc):
    """Identify embedding vs Qdrant using only code-object module names."""
    traceback = exc.__traceback__
    service = None
    while traceback is not None:
        module = traceback.tb_frame.f_globals.get("__name__", "")
        if module in {f"{__package__}.embedding", f"{__package__}.local_embedding"}:
            service = "embedding"
        elif module == "qdrant_client" or module.startswith("qdrant_client."):
            service = "qdrant"
        traceback = traceback.tb_next
    return service


def _http_status(exc):
    """Extract an integer HTTP status code from known client exceptions."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _is_tls_error(exc):
    """Detect SSL/TLS failures without reading exception message text."""
    import ssl

    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _service_error_detail(service, command, exc):
    """Return a sanitized service-attributed error detail for diagnostic commands."""
    label = "embedding service" if service == "embedding" else "Qdrant"
    if retryable(exc):
        return {
            "code": f"{service}_unavailable",
            "service": service,
            "message": (
                f"The {label} is unreachable or unavailable. "
                f"Check that the configured {label} is running and reachable, "
                f"then rerun {command}."
            ),
        }
    status = _http_status(exc)
    if status in {401, 403}:
        return {
            "code": f"{service}_auth_failed",
            "service": service,
            "message": (
                f"The {label} rejected the request (HTTP {status}). "
                f"Check the configured credentials and rerun {command}."
            ),
        }
    if status == 404:
        return {
            "code": f"{service}_not_found",
            "service": service,
            "message": (
                f"The {label} returned HTTP 404. "
                f"Check the configured model, collection or endpoint and rerun {command}."
            ),
        }
    if status is not None and 400 <= status < 500:
        return {
            "code": f"{service}_request_rejected",
            "service": service,
            "message": (
                f"The {label} rejected the request (HTTP {status}). "
                f"Check the configured settings and rerun {command}."
            ),
        }
    if _is_tls_error(exc):
        return {
            "code": f"{service}_tls_error",
            "service": service,
            "message": (
                f"TLS verification failed while contacting the {label}. "
                f"Check the endpoint certificate configuration and rerun {command}."
            ),
        }
    if isinstance(exc, ValueError):
        return {
            "code": f"{service}_invalid_response",
            "service": service,
            "message": (
                f"The {label} returned an invalid response. "
                f"Check the configured endpoint and model compatibility, then rerun {command}."
            ),
        }
    return {}


def _error_detail(exc, command=None):
    """Return the stable error code and operator message for a known failure."""
    for error_type, code, message in _ERROR_DETAILS:
        if isinstance(exc, error_type):
            text = str(exc) if message is _EXCEPTION_TEXT else message
            if isinstance(exc, UpgradeRefusedError) and text.startswith(
                "Payload indexes are still incomplete after creation:"
            ):
                text = "Payload indexes are still incomplete after creation."
            return {"code": code, "message": text}
    if command in {"doctor", "stats", "verify"}:
        # Use only code locations and numeric status codes to identify the service.
        # Exception messages, request objects and local variables can contain private data.
        service = _service_from_traceback(exc)
        if service is not None:
            return _service_error_detail(service, command, exc)
    return {}


globals()["qdrant-memory_command"] = main
