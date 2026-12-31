"""Opt-in current-turn recall, bounded degradation and delivery fencing."""

import json
import time
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from qdrant_memory.config import validate

from .test_provider import provider


def enable(memory, timeout=2.0, threshold=0.65):
    """Enable current-turn recall on an isolated test provider."""
    memory.cfg["search"]["current_turn"] = {
        "enabled": True,
        "timeout_seconds": timeout,
        "min_score": threshold,
    }


def call(memory, operation, **args):
    """Execute a scoped memory tool and require success."""
    result = json.loads(memory.handle_tool_call("qdrant_memory_" + operation, args))
    assert "error" not in result, result
    return result


@pytest.fixture
def memory(tmp_path):
    """Create a provider containing two unrelated synthetic memories."""
    p = provider(tmp_path)
    try:
        call(p, "add", text="cats prefer silver tags")
        call(p, "add", text="dogs prefer green parks")
        yield p
    finally:
        p.shutdown()


def settle(memory):
    """Wait until the bounded foreground worker has released its slot."""
    deadline = time.monotonic() + 5
    with memory._condition:
        while getattr(memory, "_current_recall", None) is not None:
            remaining = deadline - time.monotonic()
            assert remaining > 0
            memory._condition.wait(remaining)


def test_default_remains_cache_only_and_opt_in_recalls_current_question(memory, monkeypatch):
    """Preserve default misses and retrieve only relevant current-question records when enabled."""
    assert memory.prefetch("cats") == ""
    enable(memory)
    calls = []
    original = memory.store.embedder.embed_query

    def counted(query):
        """Count query embeddings made by foreground recall."""
        calls.append(query)
        return original(query)

    monkeypatch.setattr(memory.store.embedder, "embed_query", counted)
    assert memory.prefetch("cats") == "- cats prefer silver tags"
    assert memory.prefetch("  CATS ") == "- cats prefer silver tags"
    assert memory.prefetch("为什么当时没有采用它？") == "- cats prefer silver tags"
    assert calls == ["cats"]
    assert memory.prefetch("dogs") == "- dogs prefer green parks"
    assert memory.prefetch("unrelated astronomy") == ""
    assert calls == ["cats", "dogs", "unrelated astronomy"]


def test_background_cache_is_reused_only_for_matching_query(memory, monkeypatch):
    """Reuse the host's end-of-turn cache only when it answers the current question."""
    enable(memory)
    memory.queue_prefetch("cats")
    assert memory.wait_idle()
    original = memory.store.search
    calls = []

    def search(query, *args, **kwargs):
        """Record searches performed after the background cache was filled."""
        calls.append(query)
        return original(query, *args, **kwargs)

    monkeypatch.setattr(memory.store, "search", search)
    assert memory.prefetch("cats") == "- cats prefer silver tags"
    assert calls == []
    assert memory.prefetch("dogs") == "- dogs prefer green parks"
    assert calls == ["dogs"]


def test_correction_deletion_restart_and_explicit_search(memory, tmp_path):
    """Deliver corrected records, suppress deleted records and recover after restart."""
    enable(memory)
    identifier = call(memory, "search", query="cats")["memories"][0]["id"]
    assert "silver" in memory.prefetch("cats")
    call(memory, "update", id=identifier, text="cats prefer gold tags")
    assert memory.prefetch("cats") == "- cats prefer gold tags"
    call(memory, "delete", id=identifier)
    assert memory.prefetch("cats") == ""
    assert all(row["id"] != identifier for row in call(memory, "search", query="cats")["memories"])
    memory.shutdown()
    reopened = provider(tmp_path)
    try:
        enable(reopened)
        assert reopened.prefetch("cats") == ""
        assert reopened.prefetch("dogs") == "- dogs prefer green parks"
    finally:
        reopened.shutdown()


@pytest.mark.parametrize("change", ["delete", "switch", "identity", "bot", "revoke", "queue"])
def test_inflight_change_discards_current_recall(memory, monkeypatch, change):
    """Reject a search whose authorization, session or stored content changed in flight."""
    enable(memory)
    entered, release = Event(), Event()
    original = memory.store.search
    native = SimpleNamespace(owner=SimpleNamespace(blocked=False), allowed=True)
    native.can_read = lambda scope: native.allowed
    if change == "revoke":
        memory._native_owner = native

    def paused(*args, **kwargs):
        """Pause after reading storage and before releasing the writer lock."""
        hits = original(*args, **kwargs)
        entered.set()
        assert release.wait(5)
        return hits

    monkeypatch.setattr(memory.store, "search", paused)
    results = []
    thread = Thread(target=lambda: results.append(memory.prefetch("cats", session_id="first")))
    thread.start()
    deleter = None
    try:
        assert entered.wait(5)
        if change == "delete":
            identifier = next(
                str(row.id)
                for row in memory.store.scroll()
                if row.payload.get("text") == "cats prefer silver tags"
            )
            deleter = Thread(
                target=lambda: call(memory, "delete", id=identifier),
            )
            deleter.start()
            # Deletion waits for the writer lock; switch sessions as well to fence
            # delivery deterministically before releasing the paused search.
            memory.on_session_switch("first")
        elif change == "switch":
            memory.on_session_switch("second")
        elif change == "identity":
            memory.on_turn_start(2, "cats", author_id="bob")
        elif change == "bot":
            memory.on_turn_start(2, "cats", author_is_bot=True)
        elif change == "revoke":
            native.allowed = False
        elif change == "queue":
            memory.queue_prefetch("dogs")
    finally:
        release.set()
        thread.join(5)
        if deleter is not None:
            deleter.join(5)
    assert not thread.is_alive()
    assert results == [""]
    settle(memory)
    monkeypatch.setattr(memory.store, "search", original)
    assert memory.wait_idle()
    if change == "revoke":
        memory._native_owner = None
    if change == "delete":
        assert memory.prefetch("cats", session_id="first") == ""
    if change == "identity":
        assert memory.prefetch("cats", session_id="first") == ""


def test_deletion_during_search_is_fenced_by_revision(memory, monkeypatch):
    """Delete a record after the search releases storage but before delivery."""
    enable(memory)
    identifier = call(memory, "search", query="cats")["memories"][0]["id"]
    from qdrant_memory import current_recall

    original = current_recall.render

    def render_then_delete(hits, options, top_k):
        """Mutate the record before the rendered result can be published."""
        result = original(hits, options, top_k)
        call(memory, "delete", id=identifier)
        return result

    monkeypatch.setattr(current_recall, "render", render_then_delete)
    assert memory.prefetch("cats") == ""
    assert "first" not in memory._cache


def test_timeout_limits_workers_and_discards_late_result(memory, monkeypatch):
    """Return within the budget, avoid accumulating workers and recover afterward."""
    enable(memory, timeout=0.05)
    entered, release = Event(), Event()
    original = memory.store.search
    calls = []

    def paused(*args, **kwargs):
        """Hold one search beyond the foreground deadline."""
        calls.append(args[0])
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(memory.store, "search", paused)
    try:
        started = time.monotonic()
        assert memory.prefetch("cats") == ""
        assert time.monotonic() - started < 1.5
        assert entered.is_set()
        assert memory.prefetch("dogs") == ""
        assert calls == ["cats"]
    finally:
        release.set()
        settle(memory)
    assert "first" not in memory._cache
    monkeypatch.setattr(memory.store, "search", original)
    enable(memory)
    assert memory.prefetch("dogs") == "- dogs prefer green parks"


def test_busy_writer_and_service_error_degrade_safely(memory, monkeypatch):
    """Avoid waiting behind background writes and preserve explicit search after errors."""
    enable(memory)
    entered, release = Event(), Event()

    def hold():
        """Simulate a background extraction holding the writer lock."""
        with memory.runtime.lock:
            entered.set()
            release.wait(5)

    holder = Thread(target=hold)
    holder.start()
    try:
        assert entered.wait(5)
        started = time.monotonic()
        assert memory.prefetch("cats") == ""
        assert time.monotonic() - started < 1.5
    finally:
        release.set()
        holder.join(5)

    original = memory.store.search

    def fail(*args, **kwargs):
        """Simulate an unavailable search service."""
        raise TimeoutError("synthetic outage")

    monkeypatch.setattr(memory.store, "search", fail)
    assert memory.prefetch("cats") == ""
    monkeypatch.setattr(memory.store, "search", original)
    assert call(memory, "search", query="cats")["memories"][0]["text"] == "cats prefer silver tags"


def test_revoked_owner_prevents_query_egress(memory, monkeypatch):
    """Do not send a question to the embedding service after the Owner revokes access."""
    enable(memory)
    native = SimpleNamespace(owner=SimpleNamespace(blocked=False), can_read=lambda scope: False)
    memory._native_owner = native

    def unexpected(*args, **kwargs):
        """Fail if a revoked request reaches storage or embeddings."""
        pytest.fail("revoked recall performed a search")

    monkeypatch.setattr(memory.store, "search", unexpected)
    try:
        assert memory.prefetch("cats") == ""
    finally:
        memory._native_owner = None


@pytest.mark.parametrize("current_turn_enabled", [False, True])
def test_revoked_owner_prevents_background_and_shared_query_egress(
    memory, monkeypatch, current_turn_enabled
):
    """Do not query storage or shared recall endpoints after the Owner revokes access."""
    monkeypatch.setenv("HERMES_HOME", str(memory.home))
    if current_turn_enabled:
        enable(memory)
        assert "cats" in memory.prefetch("cats")
        assert memory.recall_status() is not None
    else:
        memory.queue_prefetch("cats")
        assert memory.wait_idle(5)
        assert "cats" in memory.prefetch("cats")
        assert memory.recall_status() is not None
    native = SimpleNamespace(owner=SimpleNamespace(blocked=False), can_read=lambda scope: False)
    shared = SimpleNamespace(
        settings={},
        search=lambda *args, **kwargs: pytest.fail("revoked recall queried shared endpoint"),
        render=lambda *args, **kwargs: "",
        close=lambda: None,
    )
    memory._native_owner = native
    memory._shared_recall = shared

    def unexpected(*args, **kwargs):
        """Fail if a revoked background prefetch reaches storage or embeddings."""
        pytest.fail("revoked background prefetch performed a search")

    monkeypatch.setattr(memory.store, "search", unexpected)
    try:
        memory.queue_prefetch("cats")
        assert memory.wait_idle(5)
        assert memory.prefetch("cats") == ""
        assert memory.recall_status() is None
    finally:
        memory._native_owner = None
        memory._shared_recall = None


def test_mid_search_revocation_prevents_background_cache_write(memory, monkeypatch):
    """Recheck native read grant outside locks before publishing background recall to _cache."""
    state = {"allowed": True}
    native = SimpleNamespace(
        owner=SimpleNamespace(blocked=False), can_read=lambda scope: state["allowed"]
    )
    memory._native_owner = native
    original = memory.store.search

    def revoke_during_search(*args, **kwargs):
        hits = original(*args, **kwargs)
        state["allowed"] = False
        return hits

    monkeypatch.setattr(memory.store, "search", revoke_during_search)
    try:
        memory.queue_prefetch("cats")
        assert memory.wait_idle(5)
        assert memory.session_id not in memory._cache
    finally:
        memory._native_owner = None


def test_native_can_read_handles_error_by_provider_state(memory):
    """Re-raise unexpected grant-check errors while READY; fail closed after shutdown begins."""

    def boom(_scope):
        raise RuntimeError("grant check failed")

    native = SimpleNamespace(owner=SimpleNamespace(blocked=False), can_read=boom)
    scope = memory._scope(memory.session_id)
    with pytest.raises(RuntimeError, match="grant check failed"):
        memory._native_can_read(native, scope)
    with memory._condition:
        memory._accepting = False
    try:
        assert memory._native_can_read(native, scope) is False
    finally:
        with memory._condition:
            memory._accepting = True


def test_concurrent_sessions_keep_their_own_scopes(memory):
    """Serialize bounded searches while isolating two users sharing one Runtime."""
    enable(memory)
    memory.on_session_switch("bob-session", user_id="bob")
    call_result = json.loads(
        memory.handle_tool_call(
            "qdrant_memory_add", {"text": "cats belonging to bob"}, session_id="bob-session"
        )
    )
    assert "error" not in call_result
    results = {}

    def read(session):
        """Read one session concurrently with the other user."""
        results[session] = memory.prefetch("cats", session_id=session)

    threads = [Thread(target=read, args=(s,)) for s in ("first", "bob-session")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert results == {
        "first": "- cats prefer silver tags",
        "bob-session": "- cats belonging to bob",
    }


def test_shutdown_waits_for_active_search_before_closing_storage(memory, monkeypatch):
    """Retain storage until an active foreground search exits and suppress its delivery."""
    enable(memory)
    entered, release = Event(), Event()
    original = memory.store.search

    def paused(*args, **kwargs):
        """Hold storage access while another thread begins shutdown."""
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(memory.store, "search", paused)
    results = []
    reader = Thread(target=lambda: results.append(memory.prefetch("cats")))
    reader.start()
    closer = Thread(target=memory.shutdown)
    try:
        assert entered.wait(5)
        closer.start()
        deadline = time.monotonic() + 5
        while memory.lifecycle_state == "READY" and time.monotonic() < deadline:
            time.sleep(0.005)
        assert memory.lifecycle_state != "READY"
        assert closer.is_alive()
    finally:
        release.set()
        reader.join(5)
        if closer.ident is not None:
            closer.join(5)
    assert not reader.is_alive()
    assert not closer.is_alive()
    assert results == [""]
    assert memory.lifecycle_state == "STOPPED"
    assert memory.prefetch("cats") == ""


@pytest.mark.parametrize(
    "options",
    [
        True,
        {"enabled": True},
        {"enabled": "yes", "min_score": 0.5},
        {"enabled": True, "min_score": 0.5, "timeout_seconds": 0},
        {"enabled": True, "min_score": 0.5, "timeout_seconds": 3},
        {"enabled": True, "min_score": float("nan")},
        {"enabled": True, "min_score": 0.5, "unknown": 1},
    ],
)
def test_invalid_current_turn_configuration_is_rejected(memory, options):
    """Reject unbounded waits and enabled recall without a relevance threshold."""
    memory.cfg["search"]["current_turn"] = options
    with pytest.raises(ValueError):
        validate(memory.cfg)
