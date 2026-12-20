"""Native Runtime-owned extraction under an isolated real loopback transport."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from agent.secret_scope import reset_secret_scope, set_secret_scope

from qdrant_memory.config import NATIVE_LLM_SECRET, validated_settings
from qdrant_memory.models import Scope
from qdrant_memory.provider import QdrantMemoryProvider

from .helpers import Embedder, config


class HostMustNotBeUsed:
    """Detect any regression to the host's model or embedding transport."""

    @property
    def llm(self):
        """Fail if the explicit Runtime route ever looks up the host LLM."""
        pytest.fail("Runtime-local extraction consulted the host LLM")

    @property
    def embedding(self):
        """Fail if the explicit Runtime route ever looks up the host embedding."""
        pytest.fail("Runtime-local extraction consulted the host embedding")


@pytest.fixture
def model():
    """Serve plain synthetic model JSON without any service outside loopback."""
    fixture = SimpleNamespace(
        mode="valid",
        requests=[],
        parsed={
            "memories": [
                {
                    "text": "Cats are preferred.",
                    "category": ["preference"],
                    "importance": 0.8,
                    "replacement_intent": False,
                }
            ]
        },
    )

    class Endpoint(BaseHTTPRequestHandler):
        """Record only synthetic request metadata and supply a controlled result."""

        def log_message(self, *_args):
            """Do not print fixture requests."""

        def do_POST(self):
            """Return the fixture envelope or a normal error status."""
            length = int(self.headers["Content-Length"])
            fixture.requests.append(
                (self.path, self.headers.get("Accept-Encoding"), self.headers.get("Authorization"))
            )
            request = json.loads(self.rfile.read(length))
            assert request["model"] == "local-fixture"
            mode = fixture.mode
            result = fixture.parsed if mode == "valid" else {"unexpected": "invalid-result"}
            body = json.dumps({"choices": [{"message": {"content": json.dumps(result)}}]}).encode()
            status = {"unavailable": 503, "redirect": 302}.get(mode, 200)
            self.send_response(status)
            if mode == "redirect":
                self.send_header("Location", fixture.redirect_to)
            self.send_header("Content-Length", str(len(body)))
            if mode == "unsupported-encoding":
                self.send_header("Content-Encoding", "fixture-unsupported")
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        fixture.url = f"http://127.0.0.1:{server.server_port}/v1"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield fixture
        finally:
            server.shutdown()
            thread.join(5)


def provider(model, **llm_options):
    """Build a real Hermes MemoryProvider with only its model and vectors synthetic."""
    return QdrantMemoryProvider(
        plugin_context=HostMustNotBeUsed(),
        embedder=Embedder(),
        overrides=config(
            llm={
                "mode": "runtime-local",
                "base_url": model.url,
                "model": "local-fixture",
                **llm_options,
            },
            write={"max_attempts": 1},
        ),
    )


def start(p, home, session="native-session"):
    """Open a disposable Hermes profile and drain startup recovery."""
    p.initialize(session, hermes_home=str(home))
    assert p.wait_idle()


def sync(p):
    """Submit a regular author-proven turn to Native automatic extraction."""
    p.on_turn_start(1, "", author_id="alice")
    p.sync_turn("Cats are preferred.", "ack", turn_author={"id": "alice"})
    assert p.wait_idle()


def test_native_local_extraction_preserves_scoped_work_and_closes(model, tmp_path, monkeypatch):
    """A real local HTTP call writes one fact; explicit edits use no LLM."""
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-unrelated-key")
    monkeypatch.setenv(NATIVE_LLM_SECRET, "fixture-ambient-key")
    p = provider(model)
    start(p, tmp_path)
    client = p.runtime.extractor.llm.client
    try:
        sync(p)
        assert p.ledger.stats()["events"]["COMMITTED"] == 1
        assert p.store.count(Scope("alice", "hermes")) == 1
        assert p.store.count(Scope("bob", "hermes")) == 0
        assert model.requests == [("/v1/chat/completions", "identity", None)]
        result = json.loads(p.handle_tool_call("qdrant_memory_add", {"text": "Manual fact."}))
        assert result["action"] == "ADD"
        result = json.loads(
            p.handle_tool_call(
                "qdrant_memory_update", {"id": result["id"], "text": "Edited manual fact."}
            )
        )
        assert result["action"] == "UPDATE"
        result = json.loads(p.handle_tool_call("qdrant_memory_delete", {"id": result["id"]}))
        assert result["action"] == "DELETE"
        assert len(model.requests) == 1
    finally:
        p.shutdown()
    assert client.is_closed


def test_native_local_credential_uses_matching_profile_scope(model, tmp_path, monkeypatch):
    """An explicit dedicated credential is scoped and never reads ambient provider keys."""
    monkeypatch.setenv(NATIVE_LLM_SECRET, "fixture-ambient-key")
    bound = set_secret_scope({NATIVE_LLM_SECRET: "fixture-bound-key"}, profile_home=str(tmp_path))
    p = provider(model, api_key_env=NATIVE_LLM_SECRET)
    try:
        start(p, tmp_path)
        sync(p)
        assert model.requests == [("/v1/chat/completions", "identity", "Bearer fixture-bound-key")]
    finally:
        p.shutdown()
        reset_secret_scope(bound)


@pytest.mark.parametrize("values", [None, {NATIVE_LLM_SECRET: "fixture-unstamped-key"}])
def test_native_local_requires_scope_and_home(model, tmp_path, monkeypatch, values):
    """Reject absent and unstamped scopes before invoking the host resolver."""
    monkeypatch.setenv(NATIVE_LLM_SECRET, "fixture-ambient-key")
    monkeypatch.setattr("agent.secret_scope.get_secret", lambda name: pytest.fail(name))
    bound = set_secret_scope(values)
    p = provider(model, api_key_env=NATIVE_LLM_SECRET)
    try:
        p.home = tmp_path
        with pytest.raises(ValueError, match="credential unavailable"):
            p._local_llm_secret(NATIVE_LLM_SECRET)
    finally:
        reset_secret_scope(bound)


def test_native_local_rejects_mismatched_resolver_value(model, tmp_path, monkeypatch):
    """A matching home alone cannot authorize a different host credential."""
    bound = set_secret_scope({NATIVE_LLM_SECRET: "fixture-bound-key"}, profile_home=str(tmp_path))
    monkeypatch.setattr("agent.secret_scope.get_secret", lambda name: "fixture-other-key")
    p = provider(model, api_key_env=NATIVE_LLM_SECRET)
    try:
        p.home = tmp_path
        with pytest.raises(ValueError, match="credential unavailable"):
            p._local_llm_secret(NATIVE_LLM_SECRET)
    finally:
        reset_secret_scope(bound)


@pytest.mark.parametrize("foreign", [False, True])
def test_native_local_refuses_ambient_or_foreign_secret(model, tmp_path, monkeypatch, foreign):
    """A missing or foreign scoped key fails before storage or model access."""
    monkeypatch.setenv(NATIVE_LLM_SECRET, "fixture-ambient-key")
    home = tmp_path / "profile"
    monkeypatch.setattr("agent.secret_scope.serves_routed_profile", lambda: False)
    scope_home = tmp_path / "different-profile" if foreign else home
    values = {NATIVE_LLM_SECRET: "fixture-foreign-key"} if foreign else {}
    bound = set_secret_scope(values, profile_home=str(scope_home))
    p = provider(model, api_key_env=NATIVE_LLM_SECRET)
    try:
        with pytest.raises(ValueError, match="credential unavailable"):
            start(p, home)
        assert p.lifecycle_state == "FAILED"
        assert model.requests == []
        assert not (home / "qdrant-memory" / "qdrant").exists()
    finally:
        p.shutdown()
        reset_secret_scope(bound)


@pytest.mark.parametrize("mode", ["invalid", "unsupported-encoding"])
def test_native_local_rejects_unusable_response_without_write(model, tmp_path, mode):
    """Successful HTTP still requires permitted encoding and valid structured output."""
    model.mode = mode
    p = provider(model)
    start(p, tmp_path)
    try:
        sync(p)
        assert p.store.count(Scope("alice", "hermes")) == 0
        assert p.ledger.stats()["events"]["QUARANTINED"] == 1
        assert len(model.requests) == 1
    finally:
        p.shutdown()


def test_native_local_does_not_follow_a_model_redirect(model, tmp_path):
    """The model cannot redirect a completion request to another service."""
    followups = []

    class RedirectTarget(BaseHTTPRequestHandler):
        """Observe any unexpected connection to a second synthetic endpoint."""

        def do_GET(self):
            """Record an unexpected follow-up and return a plain error."""
            followups.append(self.path)
            self.send_error(400)

        def do_POST(self):
            """Cover clients that retain the original HTTP method."""
            self.do_GET()

    with ThreadingHTTPServer(("127.0.0.1", 0), RedirectTarget) as target:
        thread = Thread(target=target.serve_forever, daemon=True)
        thread.start()
        model.mode = "redirect"
        model.redirect_to = f"http://127.0.0.1:{target.server_port}/other"
        p = provider(model)
        try:
            start(p, tmp_path)
            sync(p)
            assert p.store.count(Scope("alice", "hermes")) == 0
            assert len(model.requests) == 1
            assert not followups
        finally:
            p.shutdown()
            target.shutdown()
            thread.join(5)


def test_native_local_outage_keeps_operator_recovery_and_exact_scope(model, tmp_path):
    """No host fallback on failure; an explicit retry is recovered by the same route."""
    model.mode = "unavailable"
    first = provider(model)
    start(first, tmp_path)
    try:
        sync(first)
        assert first.ledger.stats()["events"]["FAILED"] == 1
        assert first.store.count(Scope("alice", "hermes")) == 0
        first.ledger.retry_failed()
    finally:
        first.shutdown()

    model.mode = "valid"
    second = provider(model)
    start(second, tmp_path, session="resumed-session")
    try:
        assert second.ledger.stats()["events"]["COMMITTED"] == 1
        assert second.store.count(Scope("alice", "hermes")) == 1
        assert second.store.count(Scope("bob", "hermes")) == 0
        assert len(model.requests) == 2
    finally:
        second.shutdown()


@pytest.mark.parametrize(
    "values",
    [
        {"llm": {"base_url": "https://remote.invalid/v1"}},
        {"llm": {"base_url": "http://localhost:11434/v1"}},
        {"llm": {"api_key_env": "OPENAI_API_KEY"}},
        {"llm": {"api_key": "literal-fixture"}},
        {"embedding": {"mode": "inherit", "inherit_fallback": {"dimensions": 3}}},
    ],
)
def test_native_local_validates_endpoint_credentials_and_embeddings(values):
    """Reject external routing, host credentials and inherited embeddings at config load."""
    settings = config(
        llm={"mode": "runtime-local", "base_url": "http://127.0.0.1:11434/v1", "model": "fixture"}
    )
    with pytest.raises(ValueError):
        validated_settings(settings, overrides=values)
