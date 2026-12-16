"""First-party HTTP clients use HTTPX2 boundaries without weakening TLS or retries."""

import re
from pathlib import Path

import httpx
import httpx2
import pytest
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from qdrant_memory.config import DEFAULTS, merge
from qdrant_memory.owner_llm import OwnerLLM
from qdrant_memory.qdrant_store import _reject_encoded_rest_response
from qdrant_memory.retry import retryable

ROOT = Path(__file__).resolve().parents[1]


def test_only_the_qdrant_boundary_imports_legacy_httpx():
    """Production modules must not keep first-party HTTPX 0.x imports."""
    offenders = {}
    for path in (ROOT / "qdrant_memory").glob("*.py"):
        if re.search(
            r"(?m)^\s*(?:import httpx\b|from httpx\b)",
            path.read_text(encoding="utf-8"),
        ):
            offenders[path.name] = True
    assert set(offenders) <= {"retry.py"}


def test_embedding_client_preserves_proxy_and_ca_environment_support(monkeypatch):
    """The embedding provider keeps ambient proxy and custom CA environment settings."""
    from qdrant_memory import embedding

    monkeypatch.setattr("qdrant_memory.embedding.secret", lambda _name: None)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    provider = embedding.HTTPEmbeddingProvider(
        merge(DEFAULTS["embedding"], {"base_url": "https://embed.example.test/v1"})
    )
    try:
        assert provider.client._mounts
    finally:
        provider.close()

    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/custom-ca.pem")
    with pytest.raises(FileNotFoundError):
        embedding.HTTPEmbeddingProvider(
            merge(DEFAULTS["embedding"], {"base_url": "https://embed.example.test/v1"})
        )


def test_owner_llm_disables_ambient_proxies_and_environment_ca(monkeypatch):
    """Owner LLM keeps explicit URL validation and no ambient proxy or CA overrides."""
    monkeypatch.delenv("QDRANT_MEMORY_LLM_API_KEY", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("SSL_CERT_FILE", "/nonexistent/custom-ca.pem")
    monkeypatch.setenv("SSL_CERT_DIR", "/nonexistent/custom-ca-dir")
    llm = OwnerLLM(
        {
            "mode": "override",
            "provider": "openai-compatible",
            "base_url": "https://owner.example.test/v1",
            "model": "fixture",
            "api_key_env": "",
        }
    )
    try:
        assert llm.client._mounts == {}
    finally:
        llm.close()


def test_qdrant_rest_response_guard_rejects_encoded_bodies():
    """The qdrant-client REST boundary keeps identity responses and fails closed."""
    from types import SimpleNamespace

    _reject_encoded_rest_response(SimpleNamespace(headers={}))
    _reject_encoded_rest_response(SimpleNamespace(headers={"Content-Encoding": "identity"}))
    with pytest.raises(ValueError, match="Content-Encoding"):
        _reject_encoded_rest_response(SimpleNamespace(headers={"Content-Encoding": "gzip"}))


def test_remote_qdrant_client_requests_identity_and_rejects_gzip():
    """QdrantClient public headers/hooks options stop compressed REST bodies."""
    import gzip
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from qdrant_client import QdrantClient
    from qdrant_client.http.exceptions import ResponseHandlingException

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Accept-Encoding"))
            body = gzip.compress(b'{"result": {"collections": []}, "status": "ok"}')
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = QdrantClient(
        url=f"http://127.0.0.1:{server.server_port}",
        timeout=5,
        check_compatibility=False,
        headers={"accept-encoding": "identity"},
        event_hooks={"response": [_reject_encoded_rest_response]},
    )
    try:
        with pytest.raises(ResponseHandlingException) as caught:
            client.get_collections()
        assert "Content-Encoding" in str(caught.value)
        assert seen == ["identity"]
    finally:
        client.close()
        server.shutdown()
        server.server_close()


def test_retry_classifies_httpx2_and_qdrant_third_party_boundary():
    """Retry classification covers HTTPX2 calls and qdrant-client's wrapped HTTPX errors."""
    assert retryable(httpx2.ConnectError("synthetic")) is True
    assert retryable(httpx2.ReadTimeout("synthetic")) is True
    assert retryable(ResponseHandlingException(httpx.ConnectError("synthetic"))) is True
    assert retryable(ResponseHandlingException(ValueError("synthetic"))) is False
    assert retryable(UnexpectedResponse(503, "Unavailable", b"{}", {})) is True
    assert retryable(UnexpectedResponse(400, "Bad Request", b"{}", {})) is False
