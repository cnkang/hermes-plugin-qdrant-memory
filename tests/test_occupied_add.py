"""Exercise occupied point protection through real embedded Qdrant and SQLite."""

import json
from contextlib import contextmanager
from functools import partial

import pytest

from qdrant_memory.models import content_hash, digest, payload, point_id
from qdrant_memory.owner_lifecycle import OwnerLifecycle
from qdrant_memory.runtime import WorkDeferred
from qdrant_memory.shared_service import SharedOwner
from qdrant_memory.tools import dispatch
from qdrant_memory.write_guard import COLLISION, CREATE, REPLACE, OccupiedAddError

from .helpers import grant, runtime
from .test_lifecycle_timeline import SCOPES, close_timeline, open_timeline, submit

OWN, OTHER = SCOPES
OLD = "Willow cache TTL is 300 seconds"
NEW = "Willow cache TTL is 900 seconds"
SIDE = "Rowan language is Japanese"
TARGET = point_id(OWN, "conversation", content_hash(OLD))


@contextmanager
def timeline(home):
    """Close each embedded writer before opening the next one."""
    rt = open_timeline(home)
    try:
        yield rt
    finally:
        close_timeline(rt)


def update(rt, identifier, text):
    """Use the authorized private tool, never implicit ADD, to revert."""
    return dispatch(rt, "qdrant_memory_update", {"id": identifier, "text": text}, OWN, "edit")


def rows(rt, scope=OWN):
    """Compare all IDs and values, not just the first matching retrieval."""
    points = {str(p.id): p.payload for p in rt.store.scroll(scope)}
    hits = rt.store.search(OLD, scope)
    assert {str(p.id): p.payload for p in hits} == points
    assert all(p["metadata"].get("conflicts_with") != key for key, p in points.items())
    return {key: p["text"] for key, p in points.items()}


@pytest.mark.parametrize("action", ["replay", "late", "fresh", "revert", "delete"])
def test_correction_survives_non_replacing_turns_and_restart(tmp_path, action):
    """Scope, exact IDs, search and durable state must agree after every variant."""
    with timeline(tmp_path) as rt:
        first = submit(rt, OWN, "Willow", 1, 0, f"Confirmed: {OLD}")
        side = rt.add(SIDE, OWN)["id"]
        foreign = rt.add(OLD, OTHER)["id"]
        submit(rt, OWN, "Willow", 2, 0, f"Corrected: {NEW}")
        expected = {TARGET: NEW, side: SIDE}
        assert rows(rt) == expected
        if action == "delete":
            dispatch(rt, "qdrant_memory_delete", {"id": TARGET}, OWN, "delete")
            del expected[TARGET]
            for phase, text in enumerate((OLD, NEW), 1):
                submit(rt, OWN, "Willow", phase, 2, f"Confirmed: {text}")
                assert rows(rt) == expected
        elif action == "revert":
            assert update(rt, TARGET, OLD) == {"id": TARGET, "action": "UPDATE"}
            expected[TARGET] = OLD
        else:
            offset = 0 if action == "replay" else 2
            day = 3 if action == "fresh" else 1
            key = submit(rt, OWN, "Willow", day, offset, f"Confirmed: {OLD}")
            assert (key == first) == (action == "replay")
            assert rt.ledger.row("events", key)["status"] == "COMMITTED"
        assert rows(rt) == expected
    with timeline(tmp_path) as rt:
        assert rt.recover() == 0
        assert rows(rt) == expected
        assert rows(rt, OTHER) == {foreign: OLD}
        assert rt.ledger.stats()["dedupe"].get(COLLISION, 0) == int(action in ("late", "fresh"))


@pytest.mark.parametrize("scope", SCOPES)
def test_non_matching_occupant_is_not_an_empty_slot(tmp_path, scope):
    """Even unrelated or scope-invisible occupants cannot be overwritten."""
    with timeline(tmp_path) as rt:
        rt.store.upsert([(TARGET, payload(SIDE, scope, "conversation"))])
        submit(rt, OWN, "Willow", 1, 0, f"Confirmed: {OLD}")
        assert rows(rt, scope) == {TARGET: SIDE}
        assert rt.ledger.stats()["dedupe"][COLLISION] == 1
        assert rt.ledger.stats()["operations"] == {}


def test_private_add_is_not_a_reversion_and_truncated_replay_is_still_idempotent(tmp_path):
    """A rejected ADD has no misleading success receipt or partial mutation."""
    with timeline(tmp_path) as rt:
        key = rt.add(OLD, OWN)["id"]
        update(rt, key, NEW)
        with pytest.raises(OccupiedAddError):
            rt.add(OLD, OWN)
        assert rows(rt) == {key: NEW}
        update(rt, key, OLD)
        assert rt.add(OLD, OWN) == {"action": "SKIP", "id": key}
        rt.cfg["limits"].update(max_text_bytes=8, oversize_policy="truncate")
        truncated = rt.add(SIDE, OWN)["id"]
        assert rt.add(SIDE, OWN) == {"action": "SKIP", "id": truncated}


def test_owner_lifecycle_rejects_reuse_without_blocking_explicit_reversion(tmp_path):
    """Fresh capture cannot undo a versioned edit or latch unrelated Owner writes."""
    token, policy = grant("writer", visibility="private", logical="agent")
    rt = runtime(tmp_path)
    try:
        owner = SharedOwner(rt, [policy])
        lifecycle = OwnerLifecycle(owner)
        turn = {"session_id": "s", "kind": "turn_completed", "user": OLD, "assistant": "ok"}
        lifecycle.submit(token, {**turn, "event_id": "one"})
        (record,) = owner.call(token, "qdrant_memory_search", {"query": OLD})["memories"]
        args = {"id": record["id"], "expected_version": record["version"], "request_id": "edit"}
        edit = owner.call(token, "qdrant_memory_update", {**args, "text": NEW})
        result = lifecycle.submit(token, {**turn, "event_id": "two"})
        assert result["status"] == "COMMITTED"
        assert not owner.blocked
        assert rt.ledger.stats()["dedupe"][COLLISION] == 1
        (current,) = owner.call(token, "qdrant_memory_search", {"query": OLD})["memories"]
        assert (current["text"], current["version"]) == (NEW, edit["version"])
        args.update(request_id="revert", expected_version=edit["version"], text=OLD)
        assert owner.call(token, "qdrant_memory_update", args)["id"] == record["id"]
        assert rt.store.read_payload(record["id"])["text"] == OLD
    finally:
        close_timeline(rt)


@pytest.mark.parametrize("stage", ["before_apply", "before_ack"])
@pytest.mark.parametrize("revert", [True, False])
def test_crash_recovery_replays_only_the_prepared_mutation(tmp_path, monkeypatch, stage, revert):
    """Create and exact-ID reversion replay on both sides of a lost acknowledgement."""

    def crash(*args, **kwargs):
        raise WorkDeferred()

    with timeline(tmp_path) as rt:
        if revert:
            identifier = rt.add(OLD, OWN)["id"]
            update(rt, identifier, NEW)
        else:
            identifier = point_id(OWN, "manual_tool", content_hash(OLD))
        if stage == "before_apply":
            monkeypatch.setattr(rt, "commit", crash)
        else:
            monkeypatch.setattr(rt.ledger, "finish", crash)
        write = partial(update, rt, identifier, OLD) if revert else partial(rt.add, OLD, OWN)
        with pytest.raises(WorkDeferred):
            write()
        (op,) = rt.ledger.rows("operations")
        assert op["source_id"] == (REPLACE if revert else CREATE)
    with timeline(tmp_path) as rt:
        assert rt.recover() == rt.recover() == 0
        assert rows(rt) == {identifier: OLD}
        assert rt.ledger.row("operations", op["idempotency_key"])["status"] == "COMMITTED"


@pytest.mark.parametrize("variant", ["plain", "self_link", "changed_version", "deleted", "exact"])
def test_legacy_and_interleaved_pending_writes(tmp_path, variant):
    """Keep ambiguous admitted work inspectable; an actual delete still fences it."""
    with timeline(tmp_path) as rt:
        value = payload(OLD, OWN, "conversation", created_at="2000-01-01", updated_at="2000-01-02")
        if variant == "self_link":
            value["metadata"]["conflicts_with"] = TARGET
        current = value if variant == "exact" else payload(NEW, OWN, "conversation")
        rt.store.upsert([(TARGET, current)])
        marker = (
            (REPLACE, digest({**current, "session_id": "different"}))
            if variant == "changed_version"
            else ()
        )
        op = rt.ledger.enqueue_operation(TARGET, "UPSERT", value, *marker)
        event = rt.ledger.enqueue_event({"session_id": "old", "operation_keys": [op]})
        if variant == "deleted":
            dispatch(rt, "qdrant_memory_delete", {"id": TARGET}, OWN, "delete")
    with timeline(tmp_path) as rt:
        if variant in ("deleted", "exact"):
            assert rt.recover() == 0
            assert rows(rt) == ({} if variant == "deleted" else {TARGET: OLD})
            assert rt.ledger.row("events", event)["status"] == "COMMITTED"
        else:
            assert rt.recover() > 0
            assert rows(rt) == {TARGET: NEW}
            held = rt.ledger.row("operations", op)
            assert held["status"] == rt.ledger.row("events", event)["status"] == "FAILED"
            assert json.loads(held["last_error"]) == {
                "type": "PendingWriteConflict",
                "retryable": False,
            }
            assert json.loads(held["payload_json"]) == value


def test_competing_authorized_updates_do_not_block_independent_add(tmp_path, monkeypatch):
    """Do not pick an arbitrary winner or turn siblings into failed operations."""
    with timeline(tmp_path) as rt:
        target = rt.add(OLD, OWN)["id"]
        monkeypatch.setattr(rt.extractor, "relation", lambda *a, **kw: "SUPERSEDES")
        event = {
            "kind": "turn",
            "source": "conversation",
            "session_id": "s",
            "scope": OWN.as_dict(),
            "candidates": [
                {"text": text} for text in (NEW, "Willow cache TTL is 420 seconds", SIDE)
            ],
        }
        rt.process_event(rt.ledger.enqueue_event(event))
        assert rows(rt) == {target: OLD, point_id(OWN, "conversation", content_hash(SIDE)): SIDE}
        assert rt.ledger.stats()["dedupe"]["ambiguous_target_rejected"] == 1


def mirror(rt, ordinal, text, previous=None):
    """Mirror a builtin notification using the real durable preparation path."""
    event = {
        "kind": "builtin",
        "source": "builtin_memory",
        "session_id": str(ordinal),
        "action": "replace" if previous else "add",
        "target": "user",
        "scope": OWN.as_dict(),
        "content": text,
        "metadata": {"previous_content_hash": content_hash(previous)} if previous else {},
    }
    rt.process_event(rt.ledger.enqueue_event(event))


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("edited", [False, True])
def test_builtin_pair_never_deletes_previous_before_checking_destination(tmp_path, legacy, edited):
    """Preserve repeated notifications and hold unsafe pre-upgrade replacement pairs."""
    with timeline(tmp_path) as rt:
        mirror(rt, 1, OLD)
        mirror(rt, 2, OLD)
        (target,) = rows(rt)
        if edited:
            update(rt, target, NEW)
        mirror(rt, 3, SIDE)
        side = point_id(OWN, "builtin_memory", ["user", content_hash(SIDE)])
        if legacy:
            delete = rt.ledger.enqueue_operation(
                side, "DELETE", {"content_hash": content_hash(SIDE)}
            )
            value = payload(
                OLD,
                OWN,
                "builtin_memory",
                "4",
                metadata={"target": "user", "write_origin": "on_memory_write"},
            )
            put = rt.ledger.enqueue_operation(target, "UPSERT", value)
            rt.ledger.enqueue_event(
                {
                    "kind": "builtin",
                    "session_id": "4",
                    "scope": OWN.as_dict(),
                    "target": "user",
                    "operation_keys": [delete, put],
                }
            )
            assert (rt.recover() > 0) == edited
        else:
            mirror(rt, 4, OLD, SIDE)
        if edited:
            assert rows(rt) == {target: NEW, side: SIDE}
            if not legacy:
                mirror(rt, 5, "Cedar language is English", OLD)
                assert rows(rt) == {target: NEW, side: SIDE}
        else:
            assert rows(rt) == {target: OLD}


@pytest.mark.parametrize("action", ["remove", "replace"])
@pytest.mark.parametrize("edited", [False, True])
def test_native_hook_uses_bounded_previous_hash_without_deleting_edits(tmp_path, action, edited):
    """A cutoff inside a UTF-8 character does not lose the approved deletion."""
    from .test_provider import provider

    original = "京西标识 changed over time"
    p = provider(tmp_path)
    try:
        p.cfg["limits"].update(max_text_bytes=8, oversize_policy="truncate")
        p.on_turn_start(1, "", author_id=OWN.user_id)
        p.on_memory_write("add", "user", original)
        assert p.wait_idle()
        (key,) = rows(p.runtime)
        assert rows(p.runtime) == {key: "京西"}
        if edited:
            update(p.runtime, key, "Delta")
        p.on_memory_write(
            action, "user", "Indigo" if action == "replace" else "", {"previous_content": original}
        )
        assert p.wait_idle()
        expected = ["Delta"] if edited else ["Indigo"] if action == "replace" else []
        assert list(rows(p.runtime).values()) == expected
        assert p.ledger.stats()["events"] == {"COMMITTED": 2}
    finally:
        p.shutdown()


@pytest.mark.parametrize("case", ["valid", "changed", "partial", "occupied", "truncated"])
def test_orphan_mirror_operations_before_event_link(tmp_path, case):
    """Recreate unmarked operation rows interrupted before prepare_event, then restart."""
    with timeline(tmp_path) as rt:
        if case == "truncated":
            rt.cfg["limits"].update(max_text_bytes=8, oversize_policy="truncate")
        mirror(rt, 1, OLD)
        (source,) = rows(rt)
        if case == "changed":
            update(rt, source, NEW)
        if case == "occupied":
            mirror(rt, 2, SIDE)
            update(rt, point_id(OWN, "builtin_memory", ["user", content_hash(SIDE)]), NEW)
        before = rows(rt)
        event = rt.ledger.enqueue_event(
            {
                "kind": "builtin",
                "source": "builtin_memory",
                "session_id": "interrupted",
                "action": "replace",
                "scope": OWN.as_dict(),
                "target": "user",
                "content": SIDE,
                "metadata": {"previous_content_hash": content_hash(OLD)},
            }
        )
        created = rt.ledger.row("events", event)["created_at"]
        rt.ledger.enqueue_operation(
            source,
            "DELETE",
            {"content_hash": content_hash(OLD)},
            rt.ledger.delete_fence_source(OWN),
            created,
        )
        if case != "partial":
            dest = point_id(OWN, "builtin_memory", ["user", content_hash(SIDE)])
            value = payload(
                SIDE,
                OWN,
                "builtin_memory",
                "interrupted",
                created_at=created,
                updated_at=created,
                metadata={"target": "user", "write_origin": "on_memory_write"},
            )
            rt.ledger.enqueue_operation(dest, "UPSERT", value)
    with timeline(tmp_path) as rt:
        failures = rt.recover()
        if case == "valid":
            assert failures == 0
            assert rows(rt) == {dest: SIDE}
            assert rt.ledger.row("events", event)["status"] == "COMMITTED"
        else:
            assert failures > 0
            assert rows(rt) == before
            assert rt.ledger.row("events", event)["status"] == "FAILED"


def test_quarantined_turn_after_corrected_value_is_not_reversion(tmp_path, monkeypatch):
    """Retrying a previously quarantined event must perform normal admission again."""
    token, policy = grant("writer", visibility="private", logical="agent")
    rt = runtime(tmp_path)
    try:
        owner = SharedOwner(rt, [policy])
        lifecycle = OwnerLifecycle(owner)
        event = {"session_id": "s", "kind": "turn_completed", "user": OLD, "assistant": "ok"}
        lifecycle.submit(token, {**event, "event_id": "one"})

        def fail(_):
            """Simulate deterministic invalid extraction output."""
            raise ValueError("invalid output")

        with monkeypatch.context() as patch:
            patch.setattr(rt.extractor, "extract", fail)
            result = lifecycle.submit(token, {**event, "event_id": "two"})
            assert result["status"] == "QUARANTINED"
        (old,) = owner.call(token, "qdrant_memory_search", {"query": OLD})["memories"]
        owner.call(
            token,
            "qdrant_memory_update",
            {
                "id": old["id"],
                "expected_version": old["version"],
                "text": NEW,
                "request_id": "edit",
            },
        )
        # An Agent cannot release a quarantine. Only operator retry can.
        assert lifecycle.retry(token, "two")["status"] == "QUARANTINED"
        rt.ledger.retry_failed()
        assert rt.recover() == 0
        assert lifecycle.inspect(token, "two")["status"] == "COMMITTED"
        assert rt.store.read_payload(old["id"])["text"] == NEW
        assert rt.ledger.stats()["dedupe"][COLLISION] == 1
    finally:
        close_timeline(rt)


def test_historical_self_link_is_not_a_live_relation_on_import(tmp_path):
    """A paired snapshot preserves history; only an authorized edit removes the self-link."""
    from shutil import copytree

    from qdrant_memory.inventory import export_record
    from qdrant_memory.migration import migrate

    source = tmp_path / "source"
    source.mkdir()
    original = payload(OLD, OWN, "conversation", metadata={"conflicts_with": TARGET})
    with timeline(source) as rt:
        rt.store.upsert([(TARGET, original)])
    with timeline(copytree(source, tmp_path / "restore")) as rt:
        assert rt.recover() == 0
        assert rt.store.read_payload(TARGET) == original
        exported = export_record(rt.store.get(TARGET, OWN))
        update(rt, TARGET, NEW)
        assert rows(rt) == {TARGET: NEW}
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    with timeline(fresh) as rt:
        manifest = migrate(rt, [exported], "mem0-json", "synthetic", verify=True)
        assert manifest["processed"] == 1
        (key,) = rows(rt)
        metadata = rt.store.read_payload(key)["metadata"]
        assert "conflicts_with" not in metadata
        assert metadata["legacy_mem0"] == original["metadata"]
    with timeline(source) as rt:
        assert rt.store.read_payload(TARGET) == original
