"""Assert remote Qdrant response policy on the stock SDK transport."""

import logging
from importlib.metadata import version
from threading import Event

import httpx
import pytest
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException

from qdrant_memory.qdrant_store import build_client


class _ObservedStream(httpx.SyncByteStream):
    """Record read and close separately for a small ordinary response."""

    def __init__(self):
        self.read = False
        self.closed = Event()

    def __iter__(self):
        """Yield a trivial, uncompressed body."""
        self.read = True
        yield b"{}"

    def close(self):
        """Record that the caller released the rejected response."""
        self.closed.set()


def _remote(monkeypatch, handler, *, prefer_grpc=False):
    """Route real Qdrant SDK traffic to an isolated HTTPX mock transport."""
    monkeypatch.setattr(
        "qdrant_client.QdrantClient",
        lambda **options: QdrantClient(transport=httpx.MockTransport(handler), **options),
    )
    return build_client(
        {
            "qdrant": {
                "mode": "cloud",
                "url": "https://test.invalid",
                "api_key": "synthetic-test-key",
                "timeout_seconds": 1,
                "prefer_grpc": prefer_grpc,
            }
        }
    )


@pytest.mark.parametrize("prefer_grpc", [False, True])
def test_version_probe_is_async_and_uses_guarded_rest(monkeypatch, prefer_grpc):
    """A blocked diagnostic does not block creation; the same client guards it."""
    entered = Event()
    release = Event()
    warned = Event()
    seen = []
    body = _ObservedStream()
    monkeypatch.setattr("qdrant_memory.qdrant_store.LOG.warning", lambda _: warned.set())

    def respond(request):
        seen.append((request.url.path, request.headers.get("accept-encoding")))
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, headers={"Content-Encoding": "unsupported"}, stream=body)

    client = _remote(monkeypatch, respond, prefer_grpc=prefer_grpc)
    try:
        assert entered.wait(5)
        assert not body.closed.is_set()
        release.set()
        assert body.closed.wait(5)
        assert warned.wait(5)
        assert seen == [("/", "identity")]
        assert not body.read
    finally:
        release.set()
        client.close()


def test_version_probe_preserves_mismatch_warning_without_remote_details(monkeypatch):
    """A mismatch is still reported without interpolating remote content."""
    output = []
    warned = Event()

    def warning(message):
        output.append(message)
        warned.set()

    monkeypatch.setattr("qdrant_memory.qdrant_store.LOG.warning", warning)
    client = _remote(
        monkeypatch,
        lambda _: httpx.Response(
            200, json={"title": "Qdrant", "version": "99.0.0-synthetic-sentinel"}
        ),
    )
    try:
        assert warned.wait(5)
        assert output == ["Qdrant client and server versions may be incompatible"]
    finally:
        client.close()


def test_version_probe_rejects_non_ascii_digits(monkeypatch):
    """Non-ASCII digits must never match the numeric Qdrant version series."""
    output = []
    warned = Event()

    def warning(message):
        output.append(message)
        warned.set()

    monkeypatch.setattr("qdrant_memory.qdrant_store.LOG.warning", warning)
    client = _remote(
        monkeypatch,
        lambda _: httpx.Response(200, json={"title": "Qdrant", "version": "١.٢٠.٠"}),
    )
    try:
        assert warned.wait(5)
        assert output == ["Unable to check Qdrant client-server compatibility"]
    finally:
        client.close()


def test_invalid_qdrant_version_is_not_sent_to_sdk_logging(monkeypatch, caplog):
    """Version diagnostics must not echo malformed response content."""
    warned = Event()
    logger = logging.getLogger("qdrant_memory.qdrant_store")
    real_warning = logger.warning

    def warning(message):
        real_warning(message)
        warned.set()

    monkeypatch.setattr(logger, "warning", warning)
    with caplog.at_level(logging.DEBUG):
        client = _remote(
            monkeypatch,
            lambda _: httpx.Response(
                200, json={"title": "Qdrant", "version": "invalid.fixture-redaction-sentinel"}
            ),
        )
        try:
            assert warned.wait(5)
            assert "Unable to check Qdrant client-server compatibility" in caplog.text
            assert "fixture-redaction-sentinel" not in caplog.text
        finally:
            client.close()


def test_remote_rest_guard_preserves_normal_requests(monkeypatch):
    """Preserve identity responses and auth; reject other encodings before read."""
    root_seen = Event()
    body = _ObservedStream()

    def respond(request):
        assert request.headers.get("accept-encoding") == "identity"
        assert request.headers.get("api-key") == "synthetic-test-key"
        assert request.url.scheme == "https"
        if request.url.path == "/":
            root_seen.set()
            return httpx.Response(
                200, json={"title": "Qdrant", "version": version("qdrant-client")}
            )
        if request.url.path == "/collections":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "identity"},
                json={"result": {"collections": []}, "status": "ok", "time": 0},
            )
        return httpx.Response(200, headers={"Content-Encoding": "unsupported"}, stream=body)

    client = _remote(monkeypatch, respond)
    try:
        assert root_seen.wait(5)
        assert client.get_collections().collections == []
        with pytest.raises(ResponseHandlingException, match="unsupported content encoding"):
            client.collection_exists("example")
        assert body.closed.is_set()
        assert not body.read
    finally:
        client.close()
