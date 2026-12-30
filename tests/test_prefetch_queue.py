"""Skip obsolete background recall while preserving durable work and isolation."""

import json
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from .test_provider import provider


def call(p, operation, **args):
    """Execute a memory tool and require a successful result."""
    result = json.loads(p.handle_tool_call("qdrant_memory_" + operation, args))
    assert "error" not in result, result
    return result


@pytest.fixture
def memory(tmp_path):
    """Start a disposable provider with two synthetic memories."""
    p = provider(tmp_path)
    try:
        call(p, "add", text="cats prefer silver tags")
        call(p, "add", text="dogs prefer green parks")
        yield p
    finally:
        p.shutdown()


@pytest.fixture
def gate(memory, monkeypatch):
    """Hold the worker on an active search while later jobs accumulate."""
    entered, release = Event(), Event()
    original = memory.store.search
    calls = []

    def search(query, *args, **kwargs):
        """Record searches and hold only the initial active search."""
        calls.append(query)
        if query == "active cats":
            entered.set()
            assert release.wait(10)
        return original(query, *args, **kwargs)

    monkeypatch.setattr(memory.store, "search", search)
    memory.queue_prefetch("active cats")
    assert entered.wait(5)
    try:
        yield SimpleNamespace(calls=calls, release=release)
    finally:
        release.set()


def test_superseded_jobs_skip_search_and_preserve_durable_order(memory, gate, monkeypatch):
    """Run only current searches and process every durable event in admission order."""
    processed = []
    original = memory.runtime.process_event

    def process(key):
        """Record durable event order before processing the event."""
        row = memory.ledger.row("events", key)
        processed.append(json.loads(row["payload_json"])["user"])
        return original(key)

    monkeypatch.setattr(memory.runtime, "process_event", process)
    embeddings = []
    embed = memory.store.embedder.embed_query

    def counted(text):
        """Record embedding requests made after the active search started."""
        embeddings.append(text)
        return embed(text)

    monkeypatch.setattr(memory.store.embedder, "embed_query", counted)
    for index in range(4):
        memory.queue_prefetch(f"obsolete cats {index}")
    memory.sync_turn("cats first durable turn", "ack")
    memory.sync_turn("cats second durable turn", "ack")
    memory.queue_prefetch("latest cats")
    memory.queue_prefetch("other dogs", session_id="second")
    gate.release.set()
    assert memory.wait_idle()

    assert gate.calls == [
        "active cats",
        "cats first durable turn",
        "cats second durable turn",
        "latest cats",
        "other dogs",
    ]
    assert not any(text.startswith("obsolete") for text in embeddings)
    assert processed == ["cats first durable turn", "cats second durable turn"]
    assert memory.ledger.stats()["events"]["COMMITTED"] == 2
    assert "cats second durable turn" in memory.prefetch("latest cats")
    assert "dogs prefer green parks" in memory.prefetch("other dogs", session_id="second")


@pytest.mark.parametrize("change", ["switch", "identity", "bot", "credential"])
def test_invalidated_queued_recall_does_not_search(memory, gate, change):
    """Avoid service requests after session, identity or credential invalidation."""
    memory.queue_prefetch("queued cats")
    if change == "switch":
        memory.on_session_switch("second")
    elif change == "identity":
        memory.on_turn_start(2, "cats", author_id="bob")
    elif change == "bot":
        memory.on_turn_start(2, "cats", author_is_bot=True)
    else:
        memory.queue_prefetch("password=synthetic-password-123456")
    gate.release.set()
    assert memory.wait_idle()
    assert gate.calls == ["active cats"]
    assert memory.prefetch("cats") == ""


def test_queued_search_after_deletion_reads_remaining_data(memory, monkeypatch):
    """Do not discard a current prefetch merely because stored data changed."""
    entered, release = Event(), Event()
    original = memory._run_recall

    def hold(value):
        """Pause the worker before it starts a queued recall."""
        entered.set()
        assert release.wait(10)
        return original(value)

    monkeypatch.setattr(memory, "_run_recall", hold)
    memory.queue_prefetch("cats")
    try:
        assert entered.wait(5)
        rows = call(memory, "search", query="cats")["memories"]
        identifier = next(row["id"] for row in rows if row["text"] == "cats prefer silver tags")
        call(memory, "delete", id=identifier)
        call(memory, "add", text="cats prefer gold tags")
    finally:
        release.set()
    assert memory.wait_idle()
    result = memory.prefetch("cats")
    assert "cats prefer gold tags" in result
    assert "cats prefer silver tags" not in result


def test_revoked_owner_never_receives_queued_recall(memory, gate):
    """Preserve Native Owner revocation checks for queued and completed recall."""
    native = SimpleNamespace(
        owner=SimpleNamespace(blocked=False),
        can_read=lambda scope: False,
        close=lambda: None,
    )
    memory.queue_prefetch("queued cats")
    with memory._condition:
        memory._native_owner = native
    try:
        gate.release.set()
        assert memory.wait_idle()
        assert memory.prefetch("cats") == ""
        memory.queue_prefetch("later cats")
        assert memory.wait_idle()
        assert memory.prefetch("cats") == ""
    finally:
        with memory._condition:
            memory._native_owner = None


def test_blocked_owner_delivery_remains_fenced(memory):
    """Withhold cached recall when the Native Owner becomes blocked."""
    native = SimpleNamespace(
        owner=SimpleNamespace(blocked=False),
        can_read=lambda scope: not native.owner.blocked,
        close=lambda: None,
    )
    memory._native_owner = native
    try:
        memory.queue_prefetch("cats")
        assert memory.wait_idle()
        assert "cats prefer silver tags" in memory.prefetch("cats")
        native.owner.blocked = True
        memory.queue_prefetch("cats again")
        assert memory.wait_idle()
        assert memory.prefetch("cats") == ""
    finally:
        memory._native_owner = None


def test_waiting_for_runtime_lock_rechecks_generation(memory, monkeypatch):
    """Skip a recall invalidated while its worker waited for the Runtime lock."""
    checked = Event()
    original = memory._recall_obsolete

    def observe(*args):
        """Signal that the worker passed its check before acquiring the writer."""
        result = original(*args)
        checked.set()
        return result

    searches = []
    original_search = memory.store.search

    def search(query, *args, **kwargs):
        """Record searches that reach storage."""
        searches.append(query)
        return original_search(query, *args, **kwargs)

    monkeypatch.setattr(memory, "_recall_obsolete", observe)
    monkeypatch.setattr(memory.store, "search", search)
    with memory.runtime.lock:
        memory.queue_prefetch("cats")
        assert checked.wait(5)
        memory.on_session_switch("second")
    assert memory.wait_idle()
    assert searches == []
    assert memory.prefetch("cats") == ""


def test_concurrent_sessions_publish_only_latest_generations(memory, gate):
    """Keep separate users isolated while concurrent callers replace their requests."""
    with memory._condition:
        from qdrant_memory.models import Scope

        memory._scopes["bob-session"] = Scope("bob", "hermes")
        bob = memory._scopes["bob-session"]

    def submit(session, topic):
        """Queue several replacement searches for one session."""
        for index in range(5):
            memory.queue_prefetch(f"{topic} {index}", session_id=session)

    threads = [
        Thread(target=submit, args=("first", "cats")),
        Thread(target=submit, args=("bob-session", "dogs")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    gate.release.set()
    assert memory.wait_idle()

    assert len(gate.calls) == 3
    assert "cats 4" in gate.calls and "dogs 4" in gate.calls
    assert "cats prefer silver tags" in memory.prefetch("cats", session_id="first")
    assert memory.prefetch("dogs", session_id="bob-session") == ""
    added = json.loads(
        memory.handle_tool_call(
            "qdrant_memory_add",
            {"text": "dogs belonging to bob"},
            session_id="bob-session",
        )
    )
    assert "error" not in added
    memory.queue_prefetch("dogs", session_id="bob-session")
    assert memory.wait_idle()
    assert memory._cache["bob-session"][0] == bob
    assert memory.prefetch("dogs", session_id="bob-session") == "- dogs belonging to bob"


def test_shutdown_drops_obsolete_recall_and_restart_recovers(tmp_path, monkeypatch):
    """Drain durable events during shutdown and recover the same data after restart."""
    p = provider(tmp_path)
    entered, release = Event(), Event()
    original = p.store.search
    calls = []

    def search(query, *args, **kwargs):
        """Hold an active recall until shutdown begins."""
        calls.append(query)
        if query == "active cats":
            entered.set()
            assert release.wait(10)
        return original(query, *args, **kwargs)

    monkeypatch.setattr(p.store, "search", search)
    p.queue_prefetch("active cats")
    closer = Thread(target=p.shutdown)
    try:
        assert entered.wait(5)
        p.queue_prefetch("queued cats")
        p.sync_turn("cats saved during shutdown", "ack")
        closer.start()
        with p._condition:
            assert p._condition.wait_for(lambda: p._state != "READY", timeout=5)
    finally:
        release.set()
        if closer.ident is not None:
            closer.join(10)
    assert not closer.is_alive()
    assert p.lifecycle_state == "STOPPED"
    assert calls == ["active cats", "cats saved during shutdown"]

    reopened = provider(tmp_path)
    try:
        reopened.queue_prefetch("cats")
        assert reopened.wait_idle()
        assert "cats saved during shutdown" in reopened.prefetch("cats")
        assert reopened.ledger.stats()["events"]["COMMITTED"] == 1
    finally:
        reopened.shutdown()


def test_failed_durable_event_recovers_after_obsolete_prefetch(tmp_path, monkeypatch):
    """Preserve a failed durable write for recovery despite skipped prefetch jobs."""
    p = provider(tmp_path)
    try:
        original = p.store.upsert

        def fail(records):
            """Simulate a storage outage during a durable write."""
            raise TimeoutError("synthetic write outage")

        monkeypatch.setattr(p.store, "upsert", fail)
        p.sync_turn("cats pending recovery", "ack")
        assert p.wait_idle()
        assert p.ledger.stats()["events"]["FAILED"] == 1
        monkeypatch.setattr(p.store, "upsert", original)
        p.ledger.retry_failed()
    finally:
        p.shutdown()

    reopened = provider(tmp_path)
    try:
        assert reopened.wait_idle()
        reopened.queue_prefetch("cats")
        assert reopened.wait_idle()
        assert "cats pending recovery" in reopened.prefetch("cats")
        assert reopened.ledger.stats()["events"]["COMMITTED"] == 1
    finally:
        reopened.shutdown()


def test_superseding_prefetch_drops_queued_jobs_without_delaying_writes(memory, gate):
    """Remove obsolete queued recall so a durable write is not stuck behind it."""
    for index in range(12):
        memory.queue_prefetch(f"obsolete cats {index}")
    memory.sync_turn("cats durable after burst", "ack")
    memory.queue_prefetch("latest cats")
    memory.queue_prefetch("other dogs", session_id="second")
    with memory._condition:
        queued = [(job[1], job[2][0] if job[1] == "prefetch" else None) for job in memory._jobs]
    assert queued == [("event", None), ("prefetch", memory.session_id), ("prefetch", "second")]
    gate.release.set()
    assert memory.wait_idle()
    assert gate.calls == [
        "active cats",
        "cats durable after burst",
        "latest cats",
        "other dogs",
    ]
    assert "cats durable after burst" in memory.prefetch("latest cats")
    assert "dogs prefer green parks" in memory.prefetch("other dogs", session_id="second")


def test_current_turn_keeps_newest_generation_and_other_session(memory, gate):
    """Current-turn recall still searches after obsolete background jobs are dropped."""
    memory.cfg["search"]["current_turn"] = {
        "enabled": True,
        "timeout_seconds": 2.0,
        "min_score": 0.0,
    }
    memory.queue_prefetch("obsolete cats")
    memory.queue_prefetch("latest cats")
    memory.queue_prefetch("other dogs", session_id="second")
    gate.release.set()
    assert memory.wait_idle()
    assert "obsolete cats" not in gate.calls
    assert "latest cats" in gate.calls
    assert "other dogs" in gate.calls
    assert "cats prefer silver tags" in memory.prefetch("cats")
    assert "dogs prefer green parks" in memory.prefetch("dogs", session_id="second")


def test_shutdown_keeps_recovery_after_dropping_superseded_prefetch(tmp_path, monkeypatch):
    """Shutdown still drains recovery and durable writes after obsolete prefetch is dropped."""
    p = provider(tmp_path)
    entered, release = Event(), Event()
    original = p.store.search

    def search(query, *args, **kwargs):
        """Hold an active recall until shutdown begins."""
        if query == "active cats":
            entered.set()
            assert release.wait(10)
        return original(query, *args, **kwargs)

    monkeypatch.setattr(p.store, "search", search)
    recovered = []
    original_recover = p.runtime.recover

    def recover():
        """Record that recovery still ran."""
        recovered.append(True)
        return original_recover()

    monkeypatch.setattr(p.runtime, "recover", recover)
    p.queue_prefetch("active cats")
    closer = Thread(target=p.shutdown)
    try:
        assert entered.wait(5)
        p.queue_prefetch("obsolete cats")
        p.queue_prefetch("latest cats")
        p.sync_turn("cats saved during shutdown", "ack")
        with p._condition:
            p._queue("recover", None)
        closer.start()
        with p._condition:
            assert p._condition.wait_for(lambda: p._state != "READY", timeout=5)
    finally:
        release.set()
        if closer.ident is not None:
            closer.join(10)
    assert not closer.is_alive()
    assert p.lifecycle_state == "STOPPED"
    reopened = provider(tmp_path)
    try:
        assert reopened.wait_idle()
        reopened.queue_prefetch("cats")
        assert reopened.wait_idle()
        assert "cats saved during shutdown" in reopened.prefetch("cats")
        assert reopened.ledger.stats()["events"]["COMMITTED"] == 1
    finally:
        reopened.shutdown()
