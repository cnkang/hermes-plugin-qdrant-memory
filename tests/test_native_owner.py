"""One Native Provider hosts the Owner and uses the host extractor for shared events."""

import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from qdrant_memory.provider import QdrantMemoryProvider
from qdrant_memory.shared_client import call

from .helpers import LLM, Embedder, config


@pytest.fixture
def native_recall_provider(tmp_path, monkeypatch):
    """Create authorized cached recall with a real policy loader and Native Owner."""
    from .standalone.test_device_grants import grant

    token = "r" * 40
    clients = [grant(token, "native", owner_id="hermes-user")]
    policy = tmp_path / "recall-policy.json"
    policy.write_text(json.dumps({"clients": clients}))
    policy.chmod(0o600)
    monkeypatch.setenv("QM_NATIVE_RECALL", token)
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=LLM()),
        embedder=Embedder(),
        overrides=config(
            native_owner={
                "enabled": True,
                "policy": str(policy),
                "port": 0,
                "private_token_env": "QM_NATIVE_RECALL",
            }
        ),
    )
    p.initialize("recall", hermes_home=str(tmp_path))
    try:
        p.sync_turn("cats private recall", "ack")
        assert p.wait_idle()
        p.queue_prefetch("cats")
        assert p.wait_idle()
        assert "cats private recall" in p.prefetch("cats")
        yield p, policy, clients
    finally:
        p.shutdown()


@pytest.mark.parametrize("phase", ["private", "shared_private", "shared_final"])
@pytest.mark.parametrize("change", ["none", "scope", "generation", "revision"])
def test_native_recall_policy_io_releases_condition_and_rechecks_state(
    native_recall_provider, monkeypatch, phase, change
):
    """Policy I/O permits lifecycle progress and cannot return superseded recall."""
    from contextvars import copy_context
    from threading import Event, Thread

    from qdrant_memory.models import Scope
    from qdrant_memory.shared_recall import SharedRecall

    p, _policy, _clients = native_recall_provider
    if phase != "private":
        p._shared_recall = SimpleNamespace(
            settings={},
            search=lambda *_args, **_kwargs: [{"text": "shared fixture"}],
            render=SharedRecall.render,
            close=lambda: None,
        )
    entered, release = Event(), Event()
    loader = p._native_owner.owner.grant_loader
    calls = 0

    def held_policy_loader():
        """Hold an actual policy read at the selected authorization boundary."""
        nonlocal calls
        grants = loader()
        calls += 1
        if calls == (2 if phase == "shared_final" else 1):
            entered.set()
            assert release.wait(5), "test must release the policy loader"
        return grants

    monkeypatch.setattr(p._native_owner.owner, "grant_loader", held_policy_loader)
    result = {}

    def recall():
        """Run the production prefetch path with the caller's profile context."""
        try:
            result["text"] = p.prefetch("cats")
        except Exception as exc:
            result["error"] = exc

    worker = Thread(target=copy_context().run, args=(recall,))
    worker.start()
    try:
        assert entered.wait(5), "prefetch must reach actual policy authorization"
        acquired = p._condition.acquire(timeout=0.5)
        try:
            assert acquired, "policy I/O must not hold the provider condition"
            if change == "scope":
                p._scopes[p.session_id] = Scope("different-user", None)
            elif change == "generation":
                p._generations[p.session_id] = p._generations.get(p.session_id, 0) + 1
            elif change == "revision":
                p.runtime.mutation_revision += 1
        finally:
            if acquired:
                p._condition.release()
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert "error" not in result, result.get("error")
    if change == "none":
        assert "cats private recall" in result["text"]
        if phase != "private":
            assert "shared fixture" in result["text"]
    else:
        assert result["text"] == ""


def test_native_shared_recall_reauthorizes_after_lookup(native_recall_provider):
    """Revocation during shared lookup denies both private and shared delivery."""
    from qdrant_memory.shared_recall import SharedRecall

    p, policy, clients = native_recall_provider

    def revoke_during_lookup(*_args, **_kwargs):
        """Change the real policy after initial private authorization."""
        clients[0]["revoked"] = True
        policy.write_text(json.dumps({"clients": clients}))
        return [{"text": "must not reach the host"}]

    p._shared_recall = SimpleNamespace(
        settings={}, search=revoke_during_lookup, render=SharedRecall.render, close=lambda: None
    )
    assert p.prefetch("cats") == ""


def test_policy_edits_reauthorize_without_moving_the_scope_fence(native_recall_provider):
    """An unrelated grant edit keeps cached recall. Revocation drops it."""
    from .standalone.test_device_grants import grant

    provider, policy, clients = native_recall_provider
    scope = provider._scope(provider.session_id)
    fence = provider.runtime.recall_fence(scope)
    assert fence is not None
    other = grant("z" * 40, "other-device", owner_id="hermes-user")
    other["revoked"] = True
    policy.write_text(json.dumps({"clients": [clients[0], other]}))
    policy.chmod(0o600)
    assert "cats private recall" in provider.prefetch("cats")
    assert provider.runtime.recall_fence(scope) == fence
    clients[0]["revoked"] = True
    policy.write_text(json.dumps({"clients": clients}))
    policy.chmod(0o600)
    assert provider.prefetch("cats") == ""
    assert provider.runtime.recall_fence(scope) == fence
    assert provider.runtime.mutation_revision == fence[0]


@pytest.mark.parametrize(
    "change,protected,expected",
    [
        ({"unexpected": True}, False, "Unsupported native_owner setting"),
        ({"port": True}, False, "Invalid Native Owner loopback port"),
        (
            {"private_token_env": "BAD-name"},
            False,
            "Native Owner requires credential environment names",
        ),
        ({"enable_lifecycle": "true"}, False, "Native lifecycle flag must be boolean"),
        (
            {"enable_lifecycle": True},
            False,
            "Native lifecycle events require the protected MCP gateway",
        ),
        # A remote listener without a protected destination is the unsafe case here.
        (
            {"remote_port": 0},
            False,
            "Native remote MCP requires a protected policy and a loopback port",
        ),
        # A protected destination leaves the invalid port as the only reason to deny.
        (
            {"remote_port": True},
            True,
            "Native remote MCP requires a protected policy and a loopback port",
        ),
        (
            {"remote_port": 65536},
            True,
            "Native remote MCP requires a protected policy and a loopback port",
        ),
    ],
)
def test_unsafe_native_admission_is_rejected_before_storage(tmp_path, change, protected, expected):
    """A malformed or unprotected listener cannot open a private database first."""
    from qdrant_memory.config import backend_destination, embedding_config, fingerprint
    from qdrant_memory.models import digest

    from .standalone.test_device_grants import grant

    vectors = tmp_path / "vectors"
    policy = tmp_path / "policy.json"
    settings = {
        "enabled": True,
        "policy": str(policy),
        "port": 0,
        "private_token_env": "QM_NATIVE",
        **change,
    }
    cfg = config(qdrant={"path": str(vectors)}, native_owner=settings)
    # A valid grant keeps a generic policy error from masking the gate under test.
    document = {"clients": [grant("n" * 40, "native", owner_id="hermes-user")]}
    if protected:
        document["destination"] = {
            "backend": "embedded",
            "destination": list(backend_destination(cfg["qdrant"])),
            "collection": cfg["qdrant"]["collection"],
            "embedding_fingerprint": fingerprint(embedding_config(cfg)),
            "owner_profile": digest(str(tmp_path.resolve())),
            "schema_version": 1,
            "security_mode": "local-embedded",
        }
    policy.write_text(json.dumps(document))
    policy.chmod(0o600)
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=LLM()),
        embedder=Embedder(),
        overrides=cfg,
    )
    try:
        # Windows rejects every protected destination before POSIX-only port
        # admission. Assert that precise fail-closed boundary without skipping.
        windows_protected = protected and os.name == "nt"
        error = PermissionError if windows_protected else ValueError
        message = (
            "Protected mode requires verified POSIX ownership and permissions"
            if windows_protected
            else expected
        )
        with pytest.raises(error, match=message):
            p.initialize("invalid-native", hermes_home=str(tmp_path))
        assert vectors.exists() is False
    finally:
        p.shutdown()


@pytest.mark.skipif(
    os.name == "nt", reason="Protected Owner state is POSIX-only and fails closed on Windows"
)
def test_protected_native_gateway_lifecycle_and_shutdown(tmp_path, monkeypatch):
    """The actual Native loopback MCP listener shares one Runtime and drains cleanly."""
    import httpx

    from qdrant_memory.config import backend_destination, embedding_config, fingerprint
    from qdrant_memory.models import digest

    from .standalone.test_device_grants import grant

    monkeypatch.setattr("qdrant_memory.shared_security.registry_path", lambda: tmp_path / "claims")
    token = "a" * 40
    monkeypatch.setenv("QM_NATIVE", token)
    policy = tmp_path / "native-policy.json"
    cfg = config(
        qdrant={"path": str(tmp_path / "vectors")},
        native_owner={
            "enabled": True,
            "policy": str(policy),
            "port": 0,
            "remote_port": 0,
            "allowed_hosts": ["memory.test"],
            "private_token_env": "QM_NATIVE",
            "enable_lifecycle": True,
        },
    )
    binding = {
        "backend": "embedded",
        "destination": list(backend_destination(cfg["qdrant"])),
        "collection": cfg["qdrant"]["collection"],
        "embedding_fingerprint": fingerprint(embedding_config(cfg)),
        "owner_profile": digest(str(tmp_path.resolve())),
        "schema_version": 1,
        "security_mode": "local-embedded",
    }
    policy.write_text(
        json.dumps(
            {"destination": binding, "clients": [grant(token, "mac", owner_id="hermes-user")]}
        )
    )
    policy.chmod(0o600)
    profile_config = tmp_path / "qdrant-memory.json"
    profile_config.write_text(json.dumps(cfg))
    profile_config.chmod(0o600)
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=LLM()), embedder=Embedder(), overrides=cfg
    )
    from qdrant_memory.native_owner import NativeOwner
    from qdrant_memory.provider import ProviderUnavailableError

    native_start = NativeOwner.start
    startup_denials = []

    def start_while_provider_is_initializing(owner):
        native_start(owner)
        prepared = owner.token()
        with pytest.raises(ProviderUnavailableError):
            owner.owner.call(prepared, "qdrant_memory_search", {"query": "not ready"})
        startup_denials.append("denied")

    monkeypatch.setattr(NativeOwner, "start", start_while_provider_is_initializing)
    remote_thread = None
    # Match the documented dedicated service's private startup umask. Qdrant
    # creates its own files; admission must not chmod already exposed state.
    previous_umask = os.umask(0o077)
    try:
        p.initialize("native-session", hermes_home=str(tmp_path))
        assert startup_denials == ["denied"]
        host = p._native_owner
        remote_thread = host.remote_thread
        assert host.owner.runtime is p.runtime
        host.owner.admission_check()
        port = host.remote_socket.getsockname()[1]
        event = {
            "event_id": "remote-turn",
            "session_id": "pi",
            "kind": "turn_completed",
            "user": "cats remote lifecycle",
            "assistant": "ack",
        }
        with httpx.Client(trust_env=False) as http:
            response = http.post(
                f"http://127.0.0.1:{port}/events",
                headers={"Host": "memory.test", "Authorization": "Bearer " + token},
                json=event,
            )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "COMMITTED"
        rows = call(host.url, token, "qdrant_memory_search", {"query": "cats"})["memories"]
        assert rows[0]["text"] == "cats remote lifecycle"
    finally:
        try:
            p.shutdown()
        finally:
            os.umask(previous_umask)
    assert remote_thread is not None
    assert remote_thread.is_alive() is False


def test_native_owner_lifecycle_project_handoff_and_private_isolation(tmp_path, monkeypatch):
    """Actual Native turn hooks write through one Runtime; a second client recalls."""
    tokens = {name: name[0] * 40 for name in ("native", "project", "reader")}
    clients = []
    for name, token in tokens.items():
        clients.append(
            {
                "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "principal": name,
                "owner_id": "hermes-user",
                "device_id": name,
                "logical_agent_id": "hermes" if name != "reader" else "pi",
                "space_id": "hermes-private" if name == "native" else "alpha",
                "visibility": "private" if name == "native" else "project",
                "permission": "read" if name == "reader" else "write",
            }
        )
    clients[1]["capture_rule_id"] = "explicit-user-approved-alpha"
    policy = tmp_path / "grants.json"
    policy.write_text(json.dumps({"clients": clients}))
    policy.chmod(0o600)
    for name, token in tokens.items():
        monkeypatch.setenv("QM_" + name.upper(), token)
    cfg = config(
        native_owner={
            "enabled": True,
            "policy": str(policy),
            "port": 0,
            "private_token_env": "QM_NATIVE",
            "shared_capture_token_envs": ["QM_PROJECT"],
        }
    )
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=LLM()), embedder=Embedder(), overrides=cfg
    )
    p.initialize("first", hermes_home=str(tmp_path))
    try:
        assert p.wait_idle()
        p.on_turn_start(1, "Project Alpha uses SQLite WAL.")
        p.sync_turn("Project Alpha uses SQLite WAL.", "ack")
        assert p.wait_idle()
        url = p._native_owner.url
        rows = call(url, tokens["reader"], "qdrant_memory_search", {"query": "Alpha"})["memories"]
        assert len(rows) == 1
        assert rows[0]["text"] == "Project Alpha uses SQLite WAL."
        assert rows[0]["capture_rule_id"] == "explicit-user-approved-alpha"
        private = call(url, tokens["native"], "qdrant_memory_search", {"query": "Alpha"})[
            "memories"
        ]
        assert len(private) == 1
        assert private[0]["visibility"] == "private"
        assert private[0]["id"] != rows[0]["id"]
        assert p.runtime is p._native_owner.owner.runtime
        p.queue_prefetch("Alpha")
        assert p.wait_idle()
        assert "SQLite WAL" in p.prefetch("Alpha")
        deleted = call(
            url,
            tokens["native"],
            "qdrant_memory_delete",
            {
                "id": private[0]["id"],
                "expected_version": private[0]["version"],
                "request_id": "remote-delete",
            },
        )
        assert deleted["action"] == "DELETE"
        assert p.prefetch("Alpha") == ""
        forged = call(
            url,
            tokens["reader"],
            "qdrant_memory_search",
            {"query": "Alpha", "space_id": "hermes-private"},
        )
        assert "error" in forged
        clients[1]["revoked"] = True
        policy.write_text(json.dumps({"clients": clients}))
        p.sync_turn("dogs private only", "ack")
        assert p.wait_idle()
        assert p._native_owner.owner.blocked is False
        assert p._native_owner.denied_captures == 1
        assert any(
            row["text"] == "dogs private only"
            for row in call(url, tokens["native"], "qdrant_memory_search", {"query": "dogs"})[
                "memories"
            ]
        )
        assert not any(
            row["text"] == "dogs private only"
            for row in call(url, tokens["reader"], "qdrant_memory_search", {"query": "dogs"})[
                "memories"
            ]
        )
        clients[1]["revoked"] = False
        p.queue_prefetch("dogs")
        assert p.wait_idle()
        assert "dogs private only" in p.prefetch("dogs")
        clients[0]["revoked"] = True
        policy.write_text(json.dumps({"clients": clients}))
        assert p.prefetch("dogs") == ""
        with pytest.raises(PermissionError):
            p.sync_turn("cats denied but retained", "ack")
        assert p.ledger.stats()["events"]["FAILED"] == 1
        clients[0]["revoked"] = False
        policy.write_text(json.dumps({"clients": clients}))
        # Simulate the existing explicit operator retry, then restart with the
        # restored policy. Recovery may save private data, never share the turn.
        p.ledger.retry_failed()
        p.shutdown()
        p = QdrantMemoryProvider(
            plugin_context=SimpleNamespace(llm=LLM()), embedder=Embedder(), overrides=cfg
        )
        p.initialize("next", hermes_home=str(tmp_path))
        assert p.wait_idle()
        private_rows = call(
            p._native_owner.url, tokens["native"], "qdrant_memory_search", {"query": "cats"}
        )["memories"]
        project_rows = call(
            p._native_owner.url, tokens["reader"], "qdrant_memory_search", {"query": "cats"}
        )["memories"]
        assert any(row["text"] == "cats denied but retained" for row in private_rows)
        assert not any(row["text"] == "cats denied but retained" for row in project_rows)
        p.queue_prefetch("cats")
        assert p.wait_idle()
        assert "cats denied but retained" in p.prefetch("cats")

        def failed_write(_):
            raise TimeoutError("synthetic storage acknowledgement failure")

        monkeypatch.setattr(p.store, "upsert", failed_write)
        p.sync_turn("new failing storage fact", "ack")
        assert p.wait_idle()
        assert p._native_owner.owner.blocked is True
        assert p.prefetch("cats") == ""
        assert (
            call(
                p._native_owner.url,
                tokens["native"],
                "qdrant_memory_add",
                {"text": "cannot bypass failed Native operation", "request_id": "blocked"},
            )["error"]["type"]
            == "SharedRecoveryRequiredError"
        )
    finally:
        p.shutdown()


@pytest.mark.parametrize("kind", ["turn", "builtin", "checkpoint"])
def test_native_owner_denies_tool_calls_outside_the_owner_scope(tmp_path, monkeypatch, kind):
    """A foreign identity is denied instead of writing through the private dispatch."""
    from .standalone.test_device_grants import grant

    token = "n" * 40
    monkeypatch.setenv("QM_NATIVE_SCOPE", token)
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"clients": [grant(token, "native", owner_id="hermes-user")]}))
    policy.chmod(0o600)
    cfg = config(
        native_owner={
            "enabled": True,
            "policy": str(policy),
            "port": 0,
            "private_token_env": "QM_NATIVE_SCOPE",
        }
    )
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=LLM()), embedder=Embedder(), overrides=cfg
    )
    p.initialize("first", hermes_home=str(tmp_path))
    try:
        # The Owner scope still serves its own authorized tools.
        assert "error" not in json.loads(
            p.handle_tool_call(
                "qdrant_memory_add", {"text": "cats owner scope", "request_id": "owner-add"}
            )
        )
        # Another human takes over the session.
        p.on_session_switch("first", user_id="mallory")
        denied = json.loads(
            p.handle_tool_call(
                "qdrant_memory_add", {"text": "cats foreign scope", "request_id": "foreign-add"}
            )
        )
        assert denied["error"]["type"] == "PermissionError"
        # The local dispatch fallback is unreachable, so nothing is written.
        assert p.store.count() == 1
        # Automatic hooks obey the same authority, including mixed-history checkpoints.
        attempt = {
            "turn": lambda: p.sync_turn("cats foreign lifecycle", "ack"),
            "builtin": lambda: p.on_memory_write("add", "memory", "cats foreign lifecycle"),
            "checkpoint": lambda: p.on_pre_compress(
                [{"role": "user", "content": "cats mixed history"}]
            ),
        }[kind]
        with pytest.raises(PermissionError, match="limited to its owner scope"):
            attempt()
        assert p.wait_idle()
        assert p.store.count() == 1
        failed = list(p.ledger.iter_rows("events", status="FAILED"))
        assert len(failed) == 1
        unadmitted = json.loads(failed[0]["payload_json"])
        assert unadmitted["source"] == "native_owner_unadmitted"
        if kind == "checkpoint":
            assert unadmitted["scope"]["user_id"] == "__mixed__"
        assert p._native_owner.owner.blocked is False
    finally:
        p.shutdown()


def test_extraction_failure_gates_owner_before_any_operation(tmp_path, monkeypatch):
    """A durable FAILED event cannot be overtaken merely because it has no operations."""
    from .standalone.test_device_grants import grant

    token = "x" * 40
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"clients": [grant(token, "native", owner_id="hermes-user")]}))
    policy.chmod(0o600)
    monkeypatch.setenv("QM_NATIVE_FAILURE", token)

    class FailedLLM(LLM):
        """Fail only the admitted extraction phase."""

        def complete_structured(self, **kwargs):
            raise TimeoutError("synthetic extraction failure")

    cfg = config(
        native_owner={
            "enabled": True,
            "policy": str(policy),
            "port": 0,
            "private_token_env": "QM_NATIVE_FAILURE",
        }
    )
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=FailedLLM()), embedder=Embedder(), overrides=cfg
    )
    p.initialize("first", hermes_home=str(tmp_path))
    try:
        p.sync_turn("cats", "ack")
        assert p.wait_idle()
        assert p.ledger.stats()["events"]["FAILED"] == 1
        assert p._native_owner.owner.blocked is True
        p.sync_turn("later cats", "ack")
        assert p.wait_idle()
        assert p.ledger.stats()["events"]["PENDING"] == 1
        assert p.store.count() == 0
    finally:
        p.shutdown()


def test_shared_capture_backlog_drop_keeps_the_private_event(tmp_path, monkeypatch):
    """A full shared backlog drops only that shared capture, not the private one."""
    from qdrant_memory.models import digest

    tokens = {name: name[0] * 40 for name in ("native", "project")}
    clients = []
    for name, token in tokens.items():
        clients.append(
            {
                "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "principal": name,
                "owner_id": "hermes-user",
                "device_id": name,
                "logical_agent_id": "hermes",
                "space_id": "hermes-private" if name == "native" else "alpha",
                "visibility": "private" if name == "native" else "project",
                "permission": "write",
            }
        )
    clients[1]["capture_rule_id"] = "explicit-user-approved-alpha"
    policy = tmp_path / "grants.json"
    policy.write_text(json.dumps({"clients": clients}))
    policy.chmod(0o600)
    for name, token in tokens.items():
        monkeypatch.setenv("QM_" + name.upper(), token)
    cfg = config(
        native_owner={
            "enabled": True,
            "policy": str(policy),
            "port": 0,
            "private_token_env": "QM_NATIVE",
            "shared_capture_token_envs": ["QM_PROJECT"],
        }
    )
    p = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=LLM()), embedder=Embedder(), overrides=cfg
    )
    p.initialize("first", hermes_home=str(tmp_path))
    try:
        assert p.wait_idle()
        native_owner = p._native_owner
        assert native_owner is not None
        private_authority = native_owner._capture_authority(
            native_owner.owner.authenticate(tokens["native"])
        )
        shared_authority = native_owner._capture_authority(
            native_owner.owner.authenticate(tokens["project"])
        )
        shared_digest = digest(shared_authority)
        for index in range(128):
            p.ledger.db.execute(
                "INSERT INTO events(event_id,session_id,payload_json,status,collection,owner_authority) "
                "VALUES(?,?,?,?,?,?)",
                (
                    f"shared-backlog-{index}",
                    "session",
                    "{}",
                    "QUARANTINED",
                    p.ledger.collection,
                    shared_digest,
                ),
            )
        p.ledger.db.commit()
        denied_before = native_owner.denied_captures
        p.on_turn_start(1, "Shared capture backlog fixture.")
        p.sync_turn("Shared capture backlog fixture.", "ack")
        assert p.wait_idle()
        rows = p.ledger.db.execute(
            "SELECT owner_authority FROM events WHERE event_id NOT LIKE 'shared-backlog-%'"
        ).fetchall()
        authorities = {row[0] for row in rows}
        assert digest(private_authority) in authorities
        assert shared_digest not in authorities
        counter = p.ledger.db.execute(
            "SELECT value FROM counters WHERE name=? AND collection=?",
            ("native_shared_capture_backlog_full", p.ledger.collection),
        ).fetchone()
        assert counter is not None
        assert counter[0] == 1
        assert native_owner.denied_captures == denied_before
    finally:
        p.shutdown()
