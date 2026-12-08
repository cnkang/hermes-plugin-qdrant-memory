"""Verify private prefetch through the provider and its normal mutation entry points."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread, current_thread
from types import SimpleNamespace

import pytest

from qdrant_memory.models import Scope, content_hash, payload, point_id, scope_key
from qdrant_memory.tools import dispatch

from .test_provider import provider


@pytest.fixture
def memory(tmp_path):
    """Provide a ready provider backed by a disposable destination."""
    instance = provider(tmp_path)
    try:
        yield instance
    finally:
        instance.shutdown()


def tool(memory, operation, **arguments):
    """Invoke a normal provider tool and require a successful result."""
    result = json.loads(memory.handle_tool_call("qdrant_memory_" + operation, arguments))
    assert "error" not in result
    return result


def warm(memory):
    """Wait for background recall and return the delivered text."""
    memory.queue_prefetch("cats")
    assert memory.wait_idle()
    return memory.prefetch("cats")


def test_explicit_mutations_invalidate_private_recall(memory, monkeypatch):
    """Exercise the private cache across add, duplicate, update and delete."""
    original = "cats prefer silver tags"
    replacement = "cats prefer gold tags"
    identifier = tool(memory, "add", text=original)["id"]
    assert original in warm(memory)
    assert tool(memory, "add", text=original)["action"] == "SKIP"
    assert original in memory.prefetch("cats")
    tool(memory, "add", text="cats prefer warm rooms")
    assert memory.prefetch("cats") == ""
    assert original in warm(memory)
    tool(memory, "update", id=identifier, text=replacement)
    assert memory.prefetch("cats") == ""
    assert replacement in warm(memory)
    tool(memory, "delete", id=identifier)
    assert all(row["id"] != identifier for row in tool(memory, "search", query="cats")["memories"])

    def unexpected_search(*args, **kwargs):
        pytest.fail("A cache miss must not search synchronously")

    with monkeypatch.context() as patch:
        patch.setattr(memory.store, "search", unexpected_search)
        assert memory.prefetch("cats") == ""
    assert replacement not in warm(memory)


@pytest.mark.parametrize("event", ["turn", "builtin"])
def test_worker_mutations_invalidate_private_recall(memory, event):
    """Fence recall after either kind of automatic capture."""
    tool(memory, "add", text="cats prefer silver tags")
    assert warm(memory)
    if event == "turn":
        memory.sync_turn("cats prefer warm rooms", "ack")
    else:
        memory.on_memory_write("add", "user", "cats prefer warm rooms")
    assert memory.wait_idle()
    assert memory.prefetch("cats") == ""
    assert "warm rooms" in warm(memory)


def test_mutation_during_shared_lookup_fences_private_recall(memory, monkeypatch):
    """Reject private text if the shared lookup overlaps a delete."""
    identifier = tool(memory, "add", text="cats prefer silver tags")["id"]
    assert warm(memory)

    def shared_search(query, *, budget):
        tool(memory, "delete", id=identifier)
        return []

    monkeypatch.setattr(
        memory, "_shared_recall", SimpleNamespace(settings={}, search=shared_search)
    )
    assert memory.prefetch("cats") == ""


def test_search_result_invalidated_between_read_and_publication(memory, monkeypatch):
    """Coordinate a delete after search but before cache publication."""
    identifier = tool(memory, "add", text="cats prefer silver tags")["id"]
    formatting = Event()
    release = Event()
    original_search = memory.store.search

    class PausedText:
        def __radd__(self, prefix):
            formatting.set()
            assert release.wait(5)
            return prefix + "cats prefer silver tags"

    def pause_after_search(*args, **kwargs):
        hits = original_search(*args, **kwargs)
        return [SimpleNamespace(payload={"text": PausedText()})] if hits else []

    with monkeypatch.context() as patch:
        patch.setattr(memory.store, "search", pause_after_search)
        memory.queue_prefetch("cats")
        try:
            assert formatting.wait(5)
            tool(memory, "delete", id=identifier)
        finally:
            release.set()
        assert memory.wait_idle()
        assert memory.prefetch("cats") == ""
    assert warm(memory) == ""


def test_uncertain_delete_fences_recall_during_write_and_replay(memory, monkeypatch):
    """Reject cache hits during and after an acknowledged-by-storage delete."""
    identifier = tool(memory, "add", text="cats prefer silver tags")["id"]
    assert warm(memory)
    accepted = Event()
    release = Event()
    original_delete = memory.store.delete
    result = {}

    def lose_ack(ids):
        original_delete(ids)
        accepted.set()
        assert release.wait(5)
        raise TimeoutError("synthetic lost acknowledgement")

    def delete():
        result.update(
            json.loads(memory.handle_tool_call("qdrant_memory_delete", {"id": identifier}))
        )

    with monkeypatch.context() as patch:
        patch.setattr(memory.store, "delete", lose_ack)
        writer = Thread(target=delete)
        writer.start()
        try:
            assert accepted.wait(5)
            # The write has been accepted and still holds Runtime.lock.
            assert memory.prefetch("cats") == ""
        finally:
            release.set()
            writer.join(5)
        assert not writer.is_alive()
        assert "error" in result
    memory.ledger.retry_failed()
    assert memory.runtime.recover() == 0
    assert memory.prefetch("cats") == ""
    assert warm(memory) == ""


def test_shutdown_and_reinitialization_drop_prepared_recall(memory, tmp_path):
    """Open the same durable backing store under a fresh provider attempt."""
    text = "cats prefer silver tags"
    tool(memory, "add", text=text)
    assert text in warm(memory)
    memory.shutdown()
    assert memory.prefetch("cats") == ""
    reopened = provider(tmp_path)
    try:
        assert reopened.prefetch("cats") == ""
        assert text in warm(reopened)
    finally:
        reopened.shutdown()


def test_mutation_during_cache_metric_fences_final_delivery(memory, monkeypatch):
    """Reject a cached hit superseded during metric recording without foreground I/O."""
    original = "cats prefer silver tags"
    replacement = "cats prefer gold tags"
    identifier = tool(memory, "add", text=original)["id"]
    assert original in warm(memory)
    runtime = memory.runtime
    foreground = current_thread()
    original_lock = runtime.lock
    original_measure = memory.ledger.measure

    class WriterOnlyLock:
        def __enter__(self):
            assert current_thread() is not foreground, "foreground took Runtime.lock"
            return original_lock.__enter__()

        def __exit__(self, *exc):
            return original_lock.__exit__(*exc)

    def unexpected_search(*args, **kwargs):
        pytest.fail("foreground performed a synchronous private search")

    with ThreadPoolExecutor(max_workers=1) as writer, monkeypatch.context() as patch:

        def measure(name, value):
            if name == "prefetch_cache_hit_rate":
                # Dispatch directly so the authorized writer does not need the provider condition.
                result = writer.submit(
                    dispatch,
                    runtime,
                    "qdrant_memory_update",
                    {"id": identifier, "text": replacement},
                    memory.default_scope,
                    "first",
                ).result(timeout=5)
                assert result["action"] == "UPDATE"
            return original_measure(name, value)

        patch.setattr(runtime, "lock", WriterOnlyLock())
        patch.setattr(memory.store, "search", unexpected_search)
        patch.setattr(memory.ledger, "measure", measure)
        assert memory.prefetch("cats") == ""

    fresh = warm(memory)
    assert replacement in fresh
    assert original not in fresh


def bind_user(memory, session, user_id):
    """Point one session at a user and return its scope."""
    if memory.session_id != session:
        memory.on_session_switch(session, user_id=user_id)
    memory.on_turn_start(1, "", session_id=session, author_id=user_id)
    return memory._scope(session)


def remember(memory, session, text):
    """Save one explicit fact in the session's current scope."""
    result = json.loads(
        memory.handle_tool_call("qdrant_memory_add", {"text": text}, session_id=session)
    )
    assert "error" not in result, result
    return result


def warm_session(memory, session, query="cats"):
    """Fill and return private recall for one session."""
    memory.queue_prefetch(query, session_id=session)
    assert memory.wait_idle()
    return memory.prefetch(query, session_id=session)


def test_scope_key_requires_an_explicit_identity():
    """Missing or non-string scope fields are unknown and must not be guessed."""
    assert scope_key(Scope("alice", None)) == ("alice", None)
    assert scope_key({"user_id": "alice", "agent_id": "hermes"}) == ("alice", "hermes")
    assert scope_key({"user_id": "alice", "agent_id": None}) == ("alice", None)
    assert scope_key({"user_id": "alice"}) is None
    assert scope_key({"agent_id": "hermes"}) is None
    assert scope_key({"user_id": "alice", "agent_id": 1}) is None
    assert scope_key({"user_id": 1, "agent_id": None}) is None
    assert scope_key("alice") is None


def test_unrelated_user_write_keeps_cached_recall(memory, monkeypatch):
    """A write in one user scope must not drop another user's cached recall."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    alice_fence = memory.runtime.recall_fence(memory._scope("first"))
    bob_fence = memory.runtime.recall_fence(memory._scope("second"))
    assert remember(memory, "second", "cats prefer bob linen tags")["action"] == "SKIP"
    assert memory.runtime.recall_fence(memory._scope("first")) == alice_fence
    assert memory.runtime.recall_fence(memory._scope("second")) == bob_fence
    remember(memory, "second", "cats prefer bob cotton tags")
    assert memory.runtime.mutation_revision == alice_fence[0]
    assert memory.runtime.recall_fence(memory._scope("first")) == alice_fence
    assert memory.runtime.recall_fence(memory._scope("second"))[2] == bob_fence[2] + 1

    def unexpected_search(*_args, **_kwargs):
        pytest.fail("unrelated cached recall searched synchronously")

    with monkeypatch.context() as patch:
        patch.setattr(memory.store, "search", unexpected_search)
        assert "alice silver" in memory.prefetch("cats", session_id="first")
        assert memory.prefetch("cats", session_id="second") == ""
    assert "bob cotton" in warm_session(memory, "second")
    assert "alice silver" not in memory.prefetch("cats", session_id="second")
    updated = json.loads(
        memory.handle_tool_call(
            "qdrant_memory_update",
            {"id": alice["id"], "text": "cats prefer alice gold tags"},
            session_id="first",
        )
    )
    assert updated["action"] == "UPDATE"
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob cotton" in memory.prefetch("cats", session_id="second")
    deleted = json.loads(
        memory.handle_tool_call("qdrant_memory_delete", {"id": alice["id"]}, session_id="first")
    )
    assert deleted["action"] == "DELETE"
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob cotton" in memory.prefetch("cats", session_id="second")


def test_same_scope_sessions_share_recall_invalidation(memory):
    """Sessions that name one user and agent share a single recall fence."""
    memory.on_session_switch("sibling")
    remember(memory, "first", "cats prefer shared silver tags")
    assert "shared silver" in warm_session(memory, "first")
    assert "shared silver" in warm_session(memory, "sibling")
    remember(memory, "sibling", "cats prefer shared gold tags")
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="sibling") == ""
    assert memory._scope("first") == memory._scope("sibling")


def test_other_agent_write_keeps_cached_recall(memory, monkeypatch):
    """The same user under another agent does not share the recall fence."""
    bind_user(memory, "first", "hermes-user")
    memory.on_session_switch("other", user_id="hermes-user")
    memory._scopes["other"] = Scope("hermes-user", "other-agent")
    remember(memory, "first", "cats prefer hermes silver tags")
    remember(memory, "other", "cats prefer other linen tags")
    assert "hermes silver" in warm_session(memory, "first")
    assert "other linen" in warm_session(memory, "other")
    assert "hermes silver" not in memory.prefetch("cats", session_id="other")
    remember(memory, "other", "cats prefer other cotton tags")

    def unexpected_search(*_args, **_kwargs):
        pytest.fail("other-agent write searched the hermes-agent cache")

    with monkeypatch.context() as patch:
        patch.setattr(memory.store, "search", unexpected_search)
        assert "hermes silver" in memory.prefetch("cats", session_id="first")
        assert memory.prefetch("cats", session_id="other") == ""


def test_concurrent_delete_keeps_unrelated_scope_recall(memory, monkeypatch):
    """A delete overlapping another scope's publication leaves that scope cached."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "bob linen" in warm_session(memory, "second")
    formatting, release = Event(), Event()
    original = memory.store.search

    class PausedText:
        def __radd__(self, prefix):
            formatting.set()
            assert release.wait(5)
            return prefix + "cats prefer alice silver tags"

    def pause_alice(query, scope, *args, **kwargs):
        hits = original(query, scope, *args, **kwargs)
        if getattr(scope, "user_id", None) == "alice" and hits:
            return [SimpleNamespace(payload={"text": PausedText()})]
        return hits

    monkeypatch.setattr(memory.store, "search", pause_alice)
    memory.queue_prefetch("cats", session_id="first")
    try:
        assert formatting.wait(5)
        deleted = json.loads(
            memory.handle_tool_call("qdrant_memory_delete", {"id": alice["id"]}, session_id="first")
        )
        assert deleted["action"] == "DELETE"
        assert "bob linen" in memory.prefetch("cats", session_id="second")
    finally:
        release.set()
    assert memory.wait_idle()
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")


def test_session_switch_and_reset_clear_cache_without_moving_scope_fences(memory):
    """Switch and reset are session barriers. They do not retarget scope fences."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    alice_fence = memory.runtime.recall_fence(memory._scope("first"))
    bob_fence = memory.runtime.recall_fence(memory._scope("second"))
    memory.on_session_switch("third", user_id="cara")
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""
    assert memory.runtime.recall_fence(Scope("alice", "hermes")) == alice_fence
    assert memory.runtime.recall_fence(Scope("bob", "hermes")) == bob_fence
    memory.on_session_switch("second")
    assert "bob linen" in warm_session(memory, "second")
    memory.on_session_switch("second", reset=True, user_id="bob")
    assert memory.prefetch("cats", session_id="second") == ""
    assert memory.runtime.recall_fence(Scope("bob", "hermes")) == bob_fence
    assert "bob linen" in warm_session(memory, "second")


def test_session_switch_rejects_inflight_recall(memory, monkeypatch):
    """A switch during formatting must not publish the pre-switch search."""
    bind_user(memory, "first", "alice")
    remember(memory, "first", "cats prefer alice silver tags")
    formatting, release = Event(), Event()
    original = memory.store.search

    class PausedText:
        def __radd__(self, prefix):
            formatting.set()
            assert release.wait(5)
            return prefix + "cats prefer alice silver tags"

    def pause_after_search(*args, **kwargs):
        hits = original(*args, **kwargs)
        return [SimpleNamespace(payload={"text": PausedText()})] if hits else []

    monkeypatch.setattr(memory.store, "search", pause_after_search)
    memory.queue_prefetch("cats", session_id="first")
    try:
        assert formatting.wait(5)
        memory.on_session_switch("second", user_id="bob")
    finally:
        release.set()
    assert memory.wait_idle()
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""


def test_process_restart_drops_scoped_recall(memory, tmp_path):
    """A new process starts at epoch zero and does not revive the old cache."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    memory.shutdown()
    reopened = provider(tmp_path)
    try:
        bind_user(reopened, "first", "alice")
        bind_user(reopened, "second", "bob")
        assert reopened.prefetch("cats", session_id="first") == ""
        assert reopened.prefetch("cats", session_id="second") == ""
        assert reopened.runtime.recall_fence(reopened._scope("first")) == (
            0,
            ("alice", "hermes"),
            0,
        )
        assert "alice silver" in warm_session(reopened, "first")
        assert "bob linen" in warm_session(reopened, "second")
    finally:
        reopened.shutdown()


def test_lost_ack_fences_only_the_deleted_scope(memory, monkeypatch):
    """A lost acknowledgement drops that scope and leaves the other cached."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    accepted, release = Event(), Event()
    original_delete = memory.store.delete
    result = {}

    def lose_ack(ids):
        original_delete(ids)
        accepted.set()
        assert release.wait(5)
        raise TimeoutError("synthetic lost acknowledgement")

    def delete():
        result.update(
            json.loads(
                memory.handle_tool_call(
                    "qdrant_memory_delete", {"id": alice["id"]}, session_id="first"
                )
            )
        )

    with monkeypatch.context() as patch:
        patch.setattr(memory.store, "delete", lose_ack)
        writer = Thread(target=delete)
        writer.start()
        try:
            assert accepted.wait(5)
            assert memory.prefetch("cats", session_id="first") == ""
            assert "bob linen" in memory.prefetch("cats", session_id="second")
        finally:
            release.set()
            writer.join(5)
    assert not writer.is_alive()
    assert "error" in result
    assert memory.runtime.mutation_revision == 0
    memory.ledger.retry_failed()
    assert memory.runtime.recover() == 0
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")
    assert warm_session(memory, "first") == ""


def test_recovery_replays_only_invalidate_touched_scopes(memory):
    """Pending recovery moves the replayed scope and not an idle one."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    alice = memory._scope("first")
    value = payload("cats prefer alice recovered tags", alice, "manual_tool")
    memory.runtime.operation(
        point_id(alice, "manual_tool", content_hash(value["text"])), "UPSERT", value
    )
    assert "alice silver" in memory.prefetch("cats", session_id="first")
    epoch = memory.runtime.mutation_revision
    assert memory.runtime.recover() == 0
    assert memory.runtime.mutation_revision == epoch
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")
    assert "alice recovered" in warm_session(memory, "first")


def test_superseded_upsert_drops_operation_scope_hint(memory):
    """A delete-fenced upsert must not retain its in-process scope hint."""
    bind_user(memory, "first", "alice")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    scope = memory._scope("first")
    stored = memory.store.get(alice["id"], scope)
    delete_key = memory.runtime.operation(
        alice["id"],
        "DELETE",
        {"content_hash": stored.payload["content_hash"]},
        source_id=memory.ledger.delete_fence_source(scope),
        scope=scope,
    )
    memory.runtime.commit([delete_key])
    assert memory.runtime._operation_scopes == {}
    value = payload("cats prefer alice gold tags", scope, "manual_tool")
    value["updated_at"] = "2020-01-01T00:00:00Z"
    value["created_at"] = "2020-01-01T00:00:00Z"
    key = memory.runtime.operation(alice["id"], "UPSERT", value, scope=scope)
    assert key in memory.runtime._operation_scopes
    memory.runtime.commit([key])
    assert memory.ledger.row("operations", key)["status"] == "SUPERSEDED"
    assert key not in memory.runtime._operation_scopes
    assert memory.runtime._operation_scopes == {}
    assert memory.runtime._unscoped_operations == set()


def test_delete_without_hint_uses_the_stored_point_scope(memory, monkeypatch):
    """A delete ledger row with no scope hint follows the stored payload."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    stored = memory.store.get(alice["id"], memory._scope("first"))
    seen = []
    original = memory.store.read_payload

    def spy(identifier):
        seen.append(identifier)
        return original(identifier)

    monkeypatch.setattr(memory.store, "read_payload", spy)
    epoch = memory.runtime.mutation_revision
    key = memory.ledger.enqueue_operation(
        alice["id"],
        "DELETE",
        {"content_hash": stored.payload["content_hash"]},
        source_id=memory.ledger.delete_fence_source(memory._scope("first")),
    )
    memory.runtime.commit([key])
    assert seen == [alice["id"]]
    assert memory.runtime.mutation_revision == epoch
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")


def test_delete_payload_scope_cannot_spare_the_stored_scope(memory):
    """A delete body that names another scope still fences the stored point."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    stored = memory.store.get(alice["id"], memory._scope("first"))
    epoch = memory.runtime.mutation_revision
    key = memory.ledger.enqueue_operation(
        alice["id"],
        "DELETE",
        {
            "user_id": "bob",
            "agent_id": "hermes",
            "content_hash": stored.payload["content_hash"],
        },
        source_id=memory.ledger.delete_fence_source(memory._scope("second")),
    )
    memory.runtime.commit([key])
    assert memory.store.get(alice["id"], memory._scope("first")) is None
    assert memory.runtime.mutation_revision == epoch
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")


def test_stored_scope_read_blocks_cached_delivery_until_publish(memory, monkeypatch):
    """A slow point read must not leave pre-delete recall deliverable."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    entered, release = Event(), Event()
    original = memory.store.read_payload

    def slow(identifier):
        entered.set()
        assert release.wait(5)
        return original(identifier)

    monkeypatch.setattr(memory.store, "read_payload", slow)
    key = memory.ledger.enqueue_operation(
        alice["id"],
        "DELETE",
        {"content_hash": "sha256:" + ("ab" * 32)},
        source_id=memory.ledger.delete_fence_source(memory._scope("first")),
    )
    worker = Thread(target=lambda: memory.runtime.commit([key]))
    worker.start()
    try:
        assert entered.wait(5)
        assert memory.prefetch("cats", session_id="first") == ""
        assert memory.prefetch("cats", session_id="second") == ""
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")


def test_upsert_missing_user_id_invalidates_before_the_shape_error(memory):
    """A scope-less upsert must move the epoch even though filtering then raises."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    epoch = memory.runtime.mutation_revision
    key = memory.ledger.enqueue_operation(
        str(uuid.uuid4()),
        "UPSERT",
        {"agent_id": "hermes", "text": "cats prefer unnamed tags"},
    )
    with pytest.raises(KeyError):
        memory.runtime.commit([key])
    assert memory.runtime.mutation_revision == epoch + 1
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""


def test_failed_scope_attribution_invalidates_every_scope(memory, monkeypatch):
    """If the scope cannot be read, the write still runs and every cache misses."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    epoch = memory.runtime.mutation_revision

    def fail_read(_identifier):
        raise TimeoutError("synthetic attribution failure")

    monkeypatch.setattr(memory.store, "read_payload", fail_read)
    key = memory.ledger.enqueue_operation(
        alice["id"],
        "DELETE",
        {"content_hash": "sha256:" + ("ab" * 32)},
        source_id=memory.ledger.delete_fence_source(memory._scope("first")),
    )
    memory.runtime.commit([key])
    assert memory.runtime.mutation_revision == epoch + 1
    assert memory.store.get(alice["id"], memory._scope("first")) is None
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""


def test_contradictory_scope_hint_invalidates_every_scope(memory):
    """A hint that disagrees with the payload is not a safe scope fence."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    alice = memory._scope("first")
    value = payload("cats prefer alice extra tags", alice, "manual_tool")
    epoch = memory.runtime.mutation_revision
    key = memory.runtime.operation(
        point_id(alice, "manual_tool", content_hash(value["text"])),
        "UPSERT",
        value,
        scope=memory._scope("second"),
    )
    memory.runtime.commit([key])
    assert memory.runtime.mutation_revision == epoch + 1
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""


def test_partial_scope_payload_invalidates_every_scope(memory):
    """A payload that names only part of a scope is not attributed."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    epoch = memory.runtime.mutation_revision
    key = memory.ledger.enqueue_operation(
        str(uuid.uuid4()),
        "UPSERT",
        {
            "user_id": "alice",
            "text": "cats prefer partial tags",
            "content_hash": "sha256:" + ("11" * 32),
        },
    )
    try:
        memory.runtime.commit([key])
    except Exception:
        # The write may still be attempted. The fence must already have moved.
        pass
    assert memory.runtime.mutation_revision == epoch + 1
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""


def test_unattributable_delete_invalidates_every_cached_scope(memory):
    """A delete with no payload, hint or stored point moves the destination epoch."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    epoch = memory.runtime.mutation_revision
    key = memory.ledger.enqueue_operation(
        str(uuid.uuid4()),
        "DELETE",
        {"content_hash": "sha256:" + ("cd" * 32)},
        source_id="synthetic-unscoped-delete",
    )
    memory.runtime.commit([key])
    assert memory.runtime.mutation_revision == epoch + 1
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    epoch = memory.runtime.mutation_revision
    remember(memory, "second", "cats prefer bob cotton tags")
    assert memory.runtime.mutation_revision == epoch
    assert "alice silver" in memory.prefetch("cats", session_id="first")
    assert memory.prefetch("cats", session_id="second") == ""


def test_authorization_block_drops_one_session_without_moving_fences(memory):
    """Revoking one session's authority leaves the other scope's cache in place."""
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    alice_fence = memory.runtime.recall_fence(memory._scope("first"))
    bob_fence = memory.runtime.recall_fence(memory._scope("second"))
    memory.on_turn_start(2, "", session_id="first", author_name="unattributed")
    assert "first" in memory._blocked_sessions
    assert memory.prefetch("cats", session_id="first") == ""
    assert "bob linen" in memory.prefetch("cats", session_id="second")
    assert memory.runtime.recall_fence(Scope("alice", "hermes")) == alice_fence
    assert memory.runtime.recall_fence(memory._scope("second")) == bob_fence


def test_credential_query_does_not_read_the_recall_cache(memory):
    """Credential text is rejected before a cache lookup or a service read."""
    remember(memory, "first", "cats prefer silver tags")
    assert "silver" in warm(memory)
    query = "sk-" + ("a" * 20)
    assert memory.prefetch(query) == ""
    assert "silver" in memory.prefetch("cats")


def test_direct_store_delete_is_outside_the_local_fence(memory):
    """Direct collection edits are not observed by the in-process fence.

    The profile writer lease does not cover other profiles, devices, or a
    client that mutates Qdrant without Runtime.commit. Cached text can stay
    stale until process restart, a later named write of that same scope, or
    an unattributable local write that fails closed for every scope.
    """
    bind_user(memory, "first", "alice")
    bind_user(memory, "second", "bob")
    alice = remember(memory, "first", "cats prefer alice silver tags")
    remember(memory, "second", "cats prefer bob linen tags")
    assert "alice silver" in warm_session(memory, "first")
    assert "bob linen" in warm_session(memory, "second")
    alice_fence = memory.runtime.recall_fence(memory._scope("first"))
    memory.store.delete([alice["id"]])
    assert memory.runtime.recall_fence(memory._scope("first")) == alice_fence
    assert memory.store.get(alice["id"], memory._scope("first")) is None
    # Stale delivery is the external-writer limitation, not a scoped hit.
    assert "alice silver" in memory.prefetch("cats", session_id="first")
    remember(memory, "second", "cats prefer bob cotton tags")
    assert "alice silver" in memory.prefetch("cats", session_id="first")
    epoch = memory.runtime.mutation_revision
    key = memory.ledger.enqueue_operation(
        str(uuid.uuid4()),
        "DELETE",
        {"content_hash": "sha256:" + ("ef" * 32)},
        source_id="synthetic-unscoped-delete",
    )
    memory.runtime.commit([key])
    assert memory.runtime.mutation_revision == epoch + 1
    assert memory.prefetch("cats", session_id="first") == ""
    assert memory.prefetch("cats", session_id="second") == ""
