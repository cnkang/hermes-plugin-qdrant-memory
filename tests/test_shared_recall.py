"""Native shared recall never reuses cached authorization or writes shared data."""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from qdrant_memory.config import validate
from qdrant_memory.shared_recall import SharedRecall

from .helpers import config
from .test_provider import provider


@pytest.mark.parametrize("agent_id", ["shared:v1:project", "shared:v2:logical"])
def test_private_config_rejects_reserved_owner_scope(agent_id):
    """Every config consumer must reject operator-selected Owner partitions."""
    cfg = config()
    cfg["scope"]["agent_id"] = agent_id
    with pytest.raises(ValueError, match="shared namespace"):
        validate(cfg)


def settings(**extra):
    """Return an explicitly authorized project reader configuration."""
    return {
        "enabled": True,
        "spaces": [
            {
                "space_id": "alpha",
                "visibility": "project",
                "url": "http://127.0.0.1:8765",
                "token_env": "ALPHA_TOKEN",
            }
        ],
        **extra,
    }


def test_worker_preserves_each_callers_secret_scope(monkeypatch):
    """A reused executor must resolve secrets in each request's own profile context."""
    from contextvars import ContextVar

    scoped_token = ContextVar("profile_token", default="wrong-profile" * 4)
    sent = []

    def call(url, token, name, arguments, **kwargs):
        sent.append(token)
        return {"memories": []}

    monkeypatch.setattr("qdrant_memory.shared_client.call", call)
    reader = SharedRecall(settings(), secret_reader=lambda _: scoped_token.get())
    try:
        for token in ("a" * 40, "b" * 40):
            context_token = scoped_token.set(token)
            try:
                assert reader.search("cats") == []
            finally:
                scoped_token.reset(context_token)
        assert sent == ["a" * 40, "b" * 40]
    finally:
        reader.close()


def test_explicit_null_shared_read_keeps_default_private_provider(tmp_path):
    """A validated null optional block must behave like omitted configuration."""
    (tmp_path / "qdrant-memory.json").write_text(json.dumps({"shared_read": None}))
    p = provider(tmp_path)
    try:
        assert p._shared_recall is None
        p.sync_turn("cats private", "ack")
        assert p.wait_idle()
        p.queue_prefetch("cats")
        assert p.wait_idle()
        assert "cats private" in p.prefetch("cats")
    finally:
        p.shutdown()


def test_fresh_shared_delivery_and_no_private_persistence(tmp_path, monkeypatch):
    """A revoked/deleted result must not survive in the provider recall cache."""
    calls = []
    rows = [
        {
            "id": "one",
            "text": "Project Alpha uses SQLite WAL.",
            "score": 0.9,
            "shared_protocol": "qdrant-memory-shared-v1",
            "space_id": "alpha",
            "visibility": "project",
            "version": "v1",
            "created_by": "device-a",
        }
    ]

    def call(url, token, name, arguments, **kwargs):
        calls.append(name)
        return {"memories": list(rows)}

    monkeypatch.setattr("qdrant_memory.shared_client.call", call)
    p = provider(tmp_path)
    try:
        p._shared_recall = SharedRecall(settings(), secret_reader=lambda _: "x" * 40)
        from concurrent.futures import Future

        def completed(fn, *args):
            future = Future()
            future.set_result(fn(*args))
            return future

        monkeypatch.setattr(p._shared_recall._executor, "submit", completed)
        p.sync_turn("private cats", "ack")
        assert p.wait_idle()
        p.queue_prefetch("cats")
        assert p.wait_idle()
        recalled = p.prefetch("cats")
        assert "private cats" in recalled
        assert "SQLite WAL" in recalled
        assert "alpha" in recalled
        assert "v1" in recalled
        assert "device-a" in recalled
        rows.clear()
        assert "SQLite WAL" not in p.prefetch("cats")
        assert p.store.count() == 1
        assert set(calls) == {"qdrant_memory_search"}
        p.on_turn_start(2, "", author_id="another-user")
        before = len(calls)
        assert "SQLite WAL" not in p.prefetch("cats")
        assert len(calls) == before
    finally:
        p.shutdown()


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": "true"},
        {"spaces": []},
        {"limit": True},
        {"timeout_seconds": 11},
        {"cache_ttl_seconds": 300},
        {"delivery_timeout_seconds": 0.3},
        {"delivery_timeout_seconds": True},
        {"delivery_timeout_seconds": 0},
        {
            "spaces": [
                {
                    "space_id": "x",
                    "visibility": "private",
                    "url": "http://127.0.0.1:1",
                    "token_env": "ALPHA_TOKEN",
                }
            ]
        },
        {
            "spaces": [
                {
                    "space_id": "x",
                    "visibility": "project",
                    "url": "https://evil.example",
                    "token_env": "ALPHA_TOKEN",
                }
            ]
        },
    ],
)
def test_invalid_shared_settings_rejected(change):
    """Reject settings before opening a private store or sending credentials."""
    prepared = config(shared_read=settings(**change))
    with pytest.raises(ValueError):
        validate(prepared)


def test_partial_failure_and_sanitized_diagnostics(monkeypatch):
    """One denied space cannot suppress successful authorized results."""
    cfg = settings()
    cfg["spaces"].append({**cfg["spaces"][0], "space_id": "beta"})
    recall = SharedRecall(cfg, secret_reader=lambda _: "x" * 40)

    def call(url, token, name, arguments, **kwargs):
        raise ValueError("SECRET-ERROR")

    monkeypatch.setattr("qdrant_memory.shared_client.call", call)
    assert recall.search("query") == []
    assert recall.failures == 2
    assert "x" * 40 not in repr(recall)


def test_tool_opt_in_preserves_private_result(tmp_path, monkeypatch):
    """Only search can include a separate structured shared result."""
    p = provider(tmp_path)
    try:
        p._shared_recall = SharedRecall(
            settings(include_tool_search=True), secret_reader=lambda _: "x" * 40
        )
        monkeypatch.setattr(p._shared_recall, "search", lambda _, **kwargs: [{"text": "WAL"}])
        result = json.loads(p.handle_tool_call("qdrant_memory_search", {"query": "Alpha"}))
        assert result["memories"] == []
        assert result["shared"] == [{"text": "WAL"}]
    finally:
        p.shutdown()


def test_slow_shared_read_has_bounded_delivery_and_discards_late_result(tmp_path, monkeypatch):
    """An outstanding read cannot queue or later inject stale shared results."""
    release = threading.Event()
    p = provider(tmp_path)
    try:
        p._shared_recall = SharedRecall(settings(), secret_reader=lambda _: "x" * 40)

        def slow(*args):
            release.wait(2)
            return [{"text": "stale shared"}]

        monkeypatch.setattr(p._shared_recall, "_search", slow)
        start = time.monotonic()
        assert p.prefetch("cats") == ""
        assert time.monotonic() - start < 0.5
        assert p.prefetch("cats") == ""  # bounded backpressure, no queue
        release.set()
        assert "stale shared" not in str(p._cache)
    finally:
        release.set()
        p.shutdown()


def test_author_switch_during_shared_io_cannot_deliver_old_private_cache(tmp_path, monkeypatch):
    """Adding shared I/O must not extend a private cache authorization window."""
    p = provider(tmp_path)
    started, release = threading.Event(), threading.Event()
    delivered = []
    try:
        p.sync_turn("private cats", "ack")
        assert p.wait_idle()
        p.queue_prefetch("cats")
        assert p.wait_idle()
        p._shared_recall = SharedRecall(settings(), secret_reader=lambda _: "x" * 40)

        def wait(*args, **kwargs):
            started.set()
            release.wait(2)
            return []

        monkeypatch.setattr(p._shared_recall, "search", wait)
        thread = threading.Thread(target=lambda: delivered.append(p.prefetch("cats")))
        thread.start()
        assert started.wait(2)
        p.on_turn_start(2, "", author_id="another-user")
        release.set()
        thread.join(timeout=3)
        assert delivered == [""]
    finally:
        release.set()
        p.shutdown()


def test_explicit_delivery_budget_reaches_the_bounded_wait(tmp_path, monkeypatch):
    """Honor the operator budget independently of CI thread scheduling latency."""
    from concurrent.futures import Future

    p = provider(tmp_path)
    try:
        p._shared_recall = SharedRecall(
            settings(delivery_timeout_seconds=0.2), secret_reader=lambda _: "x" * 40
        )

        completed = Future()
        completed.set_result([{"text": "authorized shared SQLite WAL"}])
        wait = completed.result
        budgets = []

        def record_wait(timeout=None):
            budgets.append(timeout)
            return wait(timeout=timeout)

        monkeypatch.setattr(completed, "result", record_wait)
        monkeypatch.setattr(p._shared_recall._executor, "submit", lambda *args: completed)
        assert "SQLite WAL" in p.prefetch("Alpha")
        assert budgets == [0.2]
    finally:
        p.shutdown()


def test_large_shared_text_preserves_provenance_and_complete_json(tmp_path, monkeypatch):
    """The context size cap must not truncate away scope/version or JSON framing."""
    p = provider(tmp_path)
    try:
        long_private = "x" * 1995 + "\n- only during drills"
        short_private = "Alpha 仅用于演练。"
        monkeypatch.setattr(
            p.store,
            "search",
            lambda *args: [
                SimpleNamespace(payload={"text": value}) for value in (long_private, short_private)
            ],
        )
        p.queue_prefetch("Alpha")
        assert p.wait_idle()
        assert p.prefetch("Alpha") == f"- {long_private}\n- {short_private}"
        p._shared_recall = SharedRecall(settings(), secret_reader=lambda _: "x" * 40)
        monkeypatch.setattr(
            p._shared_recall,
            "search",
            lambda *args, **kwargs: [
                {
                    "text": "x" * 10000,
                    "memory_id": "oversized",
                },
                {
                    "text": "只在演练期间使用。🧪",
                    "space_id": "alpha",
                    "visibility": "project",
                    "version": "v1",
                    "memory_id": "id1",
                    "created_by": "device-a",
                },
            ],
        )
        result = p.prefetch("Alpha")
        assert len(result) <= 4000
        assert result.startswith(f"- {short_private}\nShared recall")
        rows = json.loads(result.split("\n")[-1])
        assert len(rows) == 1
        assert rows[0]["text"] == "只在演练期间使用。🧪"
        assert rows[0]["space_id"] == "alpha"
        assert rows[0]["version"] == "v1"
        assert rows[0]["created_by"] == "device-a"
    finally:
        p.shutdown()


def test_shared_render_measures_escaped_text_and_metadata_before_delivery():
    """Fit the complete JSON frame and preserve order at the character boundary."""
    rows = [
        {"text": "🧪" * 500},
        {"text": "skip", "memory_id": "x" * 257},
        {"text": '引号 " 和换行\n', "space_id": "a"},
    ]
    exact = SharedRecall.render(rows[-1:])
    assert SharedRecall.render(rows, max_chars=len(exact)) == exact
    assert SharedRecall.render(rows, max_chars=len(exact) - 1) == ""
    assert SharedRecall.render(rows, max_chars=1) == ""
    ranked = [{"text": f"fact {i}"} for i in range(100)]
    prefix = SharedRecall.render(ranked[:7])
    assert SharedRecall.render(ranked, max_chars=len(prefix)) == prefix
