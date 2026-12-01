"""Verify private prefetch through the provider and its normal mutation entry points."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread, current_thread
from types import SimpleNamespace

import pytest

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
