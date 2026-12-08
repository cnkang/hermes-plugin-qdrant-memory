"""Boundary acceptance for credential screening and argument-snapshot TOCTOU."""

import asyncio
from threading import Event, Thread

import httpx
import pytest

from qdrant_memory.credential_detector import CREDENTIAL_REJECTED, CredentialContentError
from qdrant_memory.remote_client import RemoteRequestNotSent, call_remote, send_event
from qdrant_memory.shared_client import call
from qdrant_memory.shared_reader import SharedCredential, SharedReader
from qdrant_memory.shared_service import SharedOwner, make_server

from .helpers import runtime
from .standalone.test_device_grants import grant
from .test_credential_detector import SENDGRID_FIXTURE, SLACK_APP_FIXTURE

CANARY = "QmemFixture-Only-7351"
SECRET = f'Database password is "{CANARY}".'


def test_shared_client_rejects_search_before_http(monkeypatch):
    """Shared Client must refuse credential-bearing search before constructing HTTPX."""
    from qdrant_memory import shared_client

    def unexpected_client(*_args, **_kwargs):
        raise AssertionError("Rejected search reached Shared Client HTTP transport")

    monkeypatch.setattr(shared_client.httpx, "Client", unexpected_client)
    with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
        call(
            "http://127.0.0.1:8765",
            "t" * 40,
            "qdrant_memory_search",
            {"query": SLACK_APP_FIXTURE},
        )
    with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
        call(
            "http://127.0.0.1:8765",
            "t" * 40,
            "qdrant_memory_add",
            {"text": SECRET, "request_id": "blocked"},
        )


def test_shared_client_transmits_only_screened_snapshot(monkeypatch):
    """Caller mutation after screening must not change the transmitted arguments."""
    from qdrant_memory import shared_client

    captured = []
    gate = Event()

    class FakeResponse:
        status_code = 200

        def iter_raw(self):
            yield b'{"memories":[]}'

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def stream(self, method, endpoint, headers=None, json=None):
            captured.append(json)
            gate.set()
            return FakeResponse()

    monkeypatch.setattr(shared_client.httpx, "Client", FakeClient)
    arguments = {"query": "prefer cats"}
    worker = Thread(
        target=lambda: call("http://127.0.0.1:8765", "t" * 40, "qdrant_memory_search", arguments)
    )
    worker.start()
    assert gate.wait(timeout=5)
    arguments["query"] = SLACK_APP_FIXTURE
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert captured == [{"name": "qdrant_memory_search", "arguments": {"query": "prefer cats"}}]


def test_shared_reader_rejects_before_injected_transport():
    """SharedReader must refuse credentials before constructing Owner arguments."""
    called = []

    def unexpected(*args):
        called.append(args)
        raise AssertionError("Rejected SharedReader query reached transport")

    reader = SharedReader(
        [SharedCredential("http://127.0.0.1:8765", "t" * 40, "project-alpha", "project")],
        call=unexpected,
    )
    with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
        reader.search(SENDGRID_FIXTURE)
    assert called == []


def test_shared_owner_http_rejects_search_without_embedding(tmp_path, monkeypatch):
    """Owner HTTP screening remains defense in depth with zero embedding calls."""
    rt = runtime(tmp_path)
    token = "t" * 40
    owner = SharedOwner(rt, [grant(token, "mac")])

    def unexpected_embedding(_texts):
        raise AssertionError("Rejected Owner search reached embedding")

    monkeypatch.setattr(rt.store.embedder, "embed_documents", unexpected_embedding)
    monkeypatch.setattr(rt.store.embedder, "embed_query", unexpected_embedding)
    server = make_server(owner, 0)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
            call(
                f"http://127.0.0.1:{server.server_port}",
                token,
                "qdrant_memory_search",
                {"query": SECRET},
            )
        # Bypass the Shared Client screen to prove Owner-side defense in depth.
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
            response = client.post(
                f"http://127.0.0.1:{server.server_port}/v1/tool",
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept-Encoding": "identity",
                    "Content-Type": "application/json",
                    "Host": f"127.0.0.1:{server.server_port}",
                },
                json={
                    "name": "qdrant_memory_search",
                    "arguments": {"query": SLACK_APP_FIXTURE},
                },
            )
        body = response.json()
        assert response.status_code == 400
        assert body["error"]["type"] == "CredentialContentError"
        assert body["error"]["reason"] == CREDENTIAL_REJECTED
        assert CANARY not in response.text
        assert SLACK_APP_FIXTURE not in response.text
        assert rt.store.count() == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        rt.store.close()
        rt.ledger.close()


def test_remote_retry_keeps_screened_snapshot():
    """A mutation during retry delay must not replace the screened remote arguments."""
    from qdrant_memory import remote_client
    from qdrant_memory.credential_detector import detach_arguments, reject_credential_content

    transmitted = []
    attempts = {"count": 0}
    arguments = {"query": "prefer cats"}
    snapshot = detach_arguments(arguments)
    reject_credential_content(snapshot)

    async def controlled_sleep(_delay):
        arguments["query"] = SLACK_APP_FIXTURE

    async def send():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise remote_client.RemoteStatusError(503, retryable=True)
        transmitted.append(dict(snapshot))
        return {"memories": []}

    assert asyncio.run(remote_client._replay(send, sleep=controlled_sleep)) == {"memories": []}
    assert transmitted == [{"query": "prefer cats"}]
    assert snapshot == {"query": "prefer cats"}
    assert arguments["query"] == SLACK_APP_FIXTURE
    assert attempts["count"] == 2


def test_call_remote_transmits_detached_snapshot_after_setup_delay(monkeypatch):
    """call_remote must pass the screened snapshot even if the caller mutates later."""
    from qdrant_memory import remote_client

    transmitted = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def initialize(self):
            return None

        async def call_tool(self, name, arguments):
            transmitted.append((name, dict(arguments)))
            return object()

    class FakeStreams:
        async def __aenter__(self):
            return (None, None)

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class FakeHttp:
        AsyncClient = FakeClient

    import mcp
    import mcp.client.streamable_http as streamable_http

    monkeypatch.setattr(remote_client, "http_module", lambda: FakeHttp)
    monkeypatch.setattr(streamable_http, "streamable_http_client", lambda *a, **k: FakeStreams())
    monkeypatch.setattr(mcp, "ClientSession", lambda *_args, **_kwargs: FakeSession())
    monkeypatch.setattr(remote_client, "_tool_value", lambda _result: {"memories": []})

    arguments = {"query": "prefer cats"}

    async def run():
        task = asyncio.create_task(
            call_remote(
                "https://memory.test/mcp",
                "t" * 40,
                "qdrant_memory_search",
                arguments,
                retry=False,
            )
        )
        # Yield so call_remote can detach, screen and enter the fake session.
        await asyncio.sleep(0)
        arguments["query"] = SECRET
        return await task

    assert asyncio.run(run()) == {"memories": []}
    assert transmitted == [("qdrant_memory_search", {"query": "prefer cats"})]
    assert arguments["query"] == SECRET


def test_remote_search_rejection_never_builds_http_client(monkeypatch):
    """Contaminated remote search arguments fail before HTTP client construction."""
    from qdrant_memory import remote_client

    monkeypatch.setattr(
        remote_client,
        "http_module",
        lambda: (_ for _ in ()).throw(AssertionError("Rejected remote search reached HTTP")),
    )
    with pytest.raises(RemoteRequestNotSent, match=CREDENTIAL_REJECTED):
        asyncio.run(
            call_remote(
                "https://memory.test/mcp",
                "t" * 40,
                "qdrant_memory_search",
                {"query": SECRET},
            )
        )
    with pytest.raises(RemoteRequestNotSent, match=CREDENTIAL_REJECTED):
        asyncio.run(send_event("https://memory.test/mcp", "t" * 40, {"user": SENDGRID_FIXTURE}))


def test_remote_send_event_snapshot_ignores_post_screen_mutation(monkeypatch):
    """send_event must transmit the screened event snapshot, not a later mutation."""
    from qdrant_memory import remote_client

    captured = []

    async def fake_event_request(url, token, event, *, ca_file=None, path="/events"):
        captured.append(dict(event))
        return {"status": "COMMITTED"}

    monkeypatch.setattr(remote_client, "_event_request", fake_event_request)
    event = {"event_id": "safe", "user": "Prefer cats.", "assistant": "ack"}

    async def run():
        task = asyncio.create_task(
            send_event("https://memory.test/mcp", "t" * 40, event, retry=False)
        )
        await asyncio.sleep(0)
        event["user"] = SECRET
        return await task

    assert asyncio.run(run()) == {"status": "COMMITTED"}
    assert captured == [{"event_id": "safe", "user": "Prefer cats.", "assistant": "ack"}]
    assert event["user"] == SECRET
