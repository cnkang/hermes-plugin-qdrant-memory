"""A restart cut must stay replayable instead of dropping an admitted write."""

import asyncio
import ssl
from datetime import UTC, datetime

import httpx
import pytest

from qdrant_memory import remote_client
from qdrant_memory.remote_client import (
    RemoteStatusError,
    call_remote,
    control_event,
    http_module,
    remote_error,
    send_event,
)

from ..helpers import runtime
from .test_device_grants import grant

TOKEN = "a" * 40
HTTP = http_module()


def _mcp_error(code):
    """Build one official SDK protocol error with a fixed error code."""
    import mcp.shared.exceptions as exceptions
    from mcp.types import ErrorData

    legacy = getattr(exceptions, "McpError", None)
    if legacy is not None:
        return legacy(ErrorData(code=code, message="synthetic"))
    return exceptions.MCPError(code, "synthetic")


@pytest.mark.parametrize(
    ("exc", "reason", "retryable"),
    [
        (httpx.ConnectError("synthetic"), "unreachable", True),
        (httpx.ConnectTimeout("synthetic"), "unreachable", True),
        (httpx.ReadTimeout("synthetic"), "timeout", True),
        (httpx.WriteTimeout("synthetic"), "timeout", True),
        (httpx.RemoteProtocolError("synthetic"), "outcome_unknown", True),
        (httpx.ReadError("synthetic"), "outcome_unknown", True),
        (httpx.WriteError("synthetic"), "outcome_unknown", True),
        (ConnectionResetError("synthetic"), "outcome_unknown", True),
        (ConnectionAbortedError("synthetic"), "outcome_unknown", True),
        (BrokenPipeError("synthetic"), "outcome_unknown", True),
        (TimeoutError("synthetic"), "timeout", True),
        (ConnectionError("synthetic"), "unreachable", True),
        (ssl.SSLCertVerificationError("synthetic"), "tls_verification_failed", False),
        (ssl.SSLError("synthetic"), "tls_failed", False),
        (PermissionError("Remote MCP redirects are forbidden"), "protocol_error", False),
        (RemoteStatusError(302), "protocol_error", False),
        (
            ExceptionGroup(
                "unhandled",
                [
                    PermissionError("Remote MCP redirects are forbidden"),
                    httpx.ReadError("synthetic"),
                ],
            ),
            "protocol_error",
            False,
        ),
        (RemoteStatusError(401), "authentication_rejected", False),
        (RemoteStatusError(403), "authentication_rejected", False),
        (RemoteStatusError(408), "temporarily_unavailable", True),
        (RemoteStatusError(429), "temporarily_unavailable", True),
        (RemoteStatusError(502), "temporarily_unavailable", True),
        (RemoteStatusError(503), "temporarily_unavailable", True),
        (RemoteStatusError(500), "business_error", False),
        (RemoteStatusError(400, error_type="ValueError", retryable=False), "business_error", False),
        (
            RemoteStatusError(None, error_type="SharedRecoveryRequiredError", retryable=False),
            "recovery_required",
            False,
        ),
        (
            RemoteStatusError(None, error_type="SharedAdmissionError", retryable=True),
            "temporarily_unavailable",
            True,
        ),
    ],
)
def test_transport_failures_classify_for_replay(exc, reason, retryable):
    """Every transport and status class keeps one redacted, stable verdict."""
    error = remote_error(exc)
    assert error["reason"] == reason
    assert error["retryable"] is retryable


def _legacy_stream_error():
    """Return the SDK 1.x class name with the code under ``error``."""

    class McpError(Exception):
        """Stand in for one SDK 1.x transport error."""

        def __init__(self):
            """Keep the connection-closed code in the SDK 1.x location."""
            super().__init__("synthetic")
            self.error = type("ErrorData", (), {"code": -32000})()

    return McpError()


def _current_stream_error():
    """Return the SDK 2.x class name with the code on the exception."""

    class MCPError(Exception):
        """Stand in for one SDK 2.x transport error."""

        def __init__(self):
            """Keep the connection-closed code on the exception itself."""
            super().__init__("synthetic")
            self.code = -32000

    return MCPError()


@pytest.mark.parametrize(
    "exc",
    [
        _mcp_error(-32000),
        _legacy_stream_error(),
        _current_stream_error(),
        ExceptionGroup("unhandled", [ValueError("synthetic"), httpx.ReadError("synthetic")]),
    ],
)
def test_interrupted_streams_are_indeterminate(exc):
    """A closed MCP stream or a nested group must resolve to replayable state."""
    error = remote_error(exc)
    assert error["reason"] == "outcome_unknown"
    assert error["retryable"] is True


def test_deterministic_protocol_error_is_not_replayable():
    """A refused method is a determinate result, not an ambiguous write."""
    error = remote_error(_mcp_error(-32601))
    assert error["reason"] == "protocol_error"
    assert error["retryable"] is False


def test_replay_field_names_the_idempotency_key():
    """Clients learn which identifier to replay and never invent a second one."""
    cut = httpx.RemoteProtocolError("synthetic")
    assert remote_error(cut, replay="request_id")["replay"] == "request_id"
    assert remote_error(cut, replay="event_id")["replay"] == "event_id"
    assert "replay" not in remote_error(RemoteStatusError(403), replay="request_id")


class DropResponse(HTTP.AsyncBaseTransport):
    """Run the real request, then lose the response of the first N calls."""

    def __init__(self, inner, drops, match=b""):
        """Wrap one transport and record how often the matched call arrived."""
        self.inner = inner
        self.drops = drops
        self.match = match
        self.attempts = 0

    async def handle_async_request(self, request):
        """Commit service-side work, then raise as a cut connection would."""
        body = getattr(request, "content", b"") or b""
        matched = self.match in body
        response = await self.inner.handle_async_request(request)
        if matched:
            self.attempts += 1
            if self.attempts <= self.drops:
                await response.aread()
                raise httpx.ReadError("synthetic response loss", request=request)
        return response


def _shared_owner(tmp_path):
    """Build one real Owner with a writable device grant."""
    rt = runtime(tmp_path)
    return rt, grant(TOKEN, "mac")


def test_lost_tool_response_replays_to_the_same_record(tmp_path, monkeypatch):
    """A committed write with a lost response must not become a second memory."""
    from qdrant_memory.remote_gateway import create_gateway
    from qdrant_memory.shared_service import SharedOwner

    rt, device = _shared_owner(tmp_path)
    app = create_gateway(SharedOwner(rt, [device]), allowed_hosts=["memory.test"])
    constructor = HTTP.AsyncClient
    dropper = DropResponse(HTTP.ASGITransport(app=app), drops=1, match=b"tools/call")

    def local_client(**kwargs):
        """Send the adapter's own client through the response-dropping transport."""
        return constructor(transport=dropper, **kwargs)

    monkeypatch.setattr(HTTP, "AsyncClient", local_client)

    async def check():
        async with app.router.lifespan_context(app):
            first = await call_remote(
                "https://memory.test/mcp",
                TOKEN,
                "qdrant_memory_add",
                {"text": "cats synthetic retry", "request_id": "retry-1"},
            )
            replay = await call_remote(
                "https://memory.test/mcp",
                TOKEN,
                "qdrant_memory_add",
                {"text": "cats synthetic retry", "request_id": "retry-1"},
            )
            return first, replay

    try:
        result, replay = asyncio.run(check())
        # One dropped tool response plus one successful replay after it.
        assert dropper.attempts == 3
        assert result["action"] == "ADD"
        assert replay == result
        assert rt.store.count() == 1
        assert rt.ledger.db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
        assert rt.ledger.db.execute("SELECT COUNT(*) FROM shared_requests_v1").fetchone()[0] == 1
    finally:
        rt.ledger.close()
        rt.store.close()


def test_lost_event_response_replays_to_the_same_event(tmp_path, monkeypatch):
    """A turn committed before the cut keeps one event and one memory."""
    from qdrant_memory.owner_lifecycle import OwnerLifecycle
    from qdrant_memory.remote_gateway import create_gateway
    from qdrant_memory.shared_service import SharedOwner

    rt, device = _shared_owner(tmp_path)
    lifecycle = OwnerLifecycle(SharedOwner(rt, [device]))
    app = create_gateway(lifecycle.owner, allowed_hosts=["memory.test"], lifecycle=lifecycle)
    constructor = httpx.AsyncClient
    dropper = DropResponse(httpx.ASGITransport(app=app), drops=1)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=dropper, **kwargs),
    )
    event = {
        "event_id": "turn-1",
        "session_id": "session-1",
        "kind": "turn_completed",
        "user": "cats synthetic lifecycle retry",
        "assistant": "ack",
    }

    async def check():
        async with app.router.lifespan_context(app):
            return await send_event("https://memory.test/mcp", TOKEN, event)

    try:
        result = asyncio.run(check())
        assert dropper.attempts == 2
        assert result["status"] == "COMMITTED"
        assert rt.ledger.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        assert rt.ledger.db.execute("SELECT COUNT(*) FROM owner_events_v1").fetchone()[0] == 1
        assert rt.store.count() == 1
    finally:
        rt.ledger.close()
        rt.store.close()


def test_rejection_is_not_replayed(tmp_path, monkeypatch):
    """A 401 never turns into a retry storm against a live service."""
    from qdrant_memory.remote_gateway import create_gateway
    from qdrant_memory.shared_service import SharedOwner

    rt, device = _shared_owner(tmp_path)
    app = create_gateway(SharedOwner(rt, [device]), allowed_hosts=["memory.test"])
    constructor = httpx.AsyncClient
    attempts = []

    def rejected(_request):
        """Answer every attempt with an authentication rejection."""
        attempts.append(1)
        return httpx.Response(401)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(rejected), **kwargs),
    )

    async def check():
        async with app.router.lifespan_context(app):
            await send_event("https://memory.test/mcp", TOKEN, {"event_id": "turn-1"})

    try:
        prepared = check()
        with pytest.raises(BaseExceptionGroup) as caught:
            asyncio.run(prepared)
        failure = remote_error(caught.value)
        assert failure["reason"] == "authentication_rejected"
        assert failure["retryable"] is False
        assert len(attempts) == 1
    finally:
        rt.ledger.close()
        rt.store.close()


def test_tool_path_authentication_rejection_is_not_replayed(tmp_path, monkeypatch):
    """A 401 from the real Gateway stays final instead of becoming a replay."""
    from qdrant_memory.remote_gateway import create_gateway
    from qdrant_memory.shared_service import SharedOwner

    rt, device = _shared_owner(tmp_path)
    app = create_gateway(SharedOwner(rt, [device]), allowed_hosts=["memory.test"])
    constructor = HTTP.AsyncClient
    counter = DropResponse(HTTP.ASGITransport(app=app), drops=0)
    monkeypatch.setattr(
        HTTP,
        "AsyncClient",
        lambda **kwargs: constructor(transport=counter, **kwargs),
    )

    async def check():
        async with app.router.lifespan_context(app):
            await call_remote(
                "https://memory.test/mcp",
                "b" * 40,
                "qdrant_memory_search",
                {"query": "cats"},
            )

    try:
        prepared = check()
        with pytest.raises(BaseExceptionGroup) as caught:
            asyncio.run(prepared)
        failure = remote_error(caught.value)
        assert failure["reason"] == "authentication_rejected"
        assert failure["retryable"] is False
        assert counter.attempts == 1
    finally:
        rt.ledger.close()
        rt.store.close()


def test_lost_control_response_replays_one_cancellation(tmp_path, monkeypatch):
    """A lost cancel response converges on the same cancelled event."""
    from qdrant_memory.owner_lifecycle import OwnerLifecycle
    from qdrant_memory.remote_gateway import create_gateway
    from qdrant_memory.shared_service import SharedOwner

    rt, device = _shared_owner(tmp_path)
    lifecycle = OwnerLifecycle(SharedOwner(rt, [device]))
    monkeypatch.setattr(rt, "process_event", lambda _: None)
    app = create_gateway(lifecycle.owner, allowed_hosts=["memory.test"], lifecycle=lifecycle)
    constructor = httpx.AsyncClient
    dropper = DropResponse(httpx.ASGITransport(app=app), drops=1, match=b'"cancel"')
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=dropper, **kwargs),
    )
    event = {
        "event_id": "turn-1",
        "session_id": "session-1",
        "kind": "turn_completed",
        "user": "cats synthetic cancel",
        "assistant": "ack",
    }

    async def check():
        async with app.router.lifespan_context(app):
            lifecycle.submit(TOKEN, event)
            return await control_event("https://memory.test/mcp", TOKEN, "turn-1", "cancel")

    try:
        result = asyncio.run(check())
        assert dropper.attempts == 2
        assert result["status"] == "CANCELLED"
        assert rt.ledger.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        assert rt.ledger.db.execute("SELECT status FROM events").fetchone()["status"] == "CANCELLED"
    finally:
        rt.ledger.close()
        rt.store.close()


def test_replay_budget_and_jitter_are_bounded(monkeypatch):
    """Three attempts with capped jitter, then the caller owns the retry."""
    import qdrant_memory.remote_client as module

    sleeps = []

    async def sleep(delay):
        """Record one backoff delay without waiting."""
        sleeps.append(delay)

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)
    attempts = []

    async def cut():
        """Fail with a replayable cut on every attempt."""
        attempts.append(1)
        raise httpx.RemoteProtocolError("synthetic")

    prepared = module._replay(cut)
    with pytest.raises(httpx.RemoteProtocolError):
        asyncio.run(prepared)
    assert len(attempts) == module.RETRY_ATTEMPTS
    assert len(sleeps) == module.RETRY_ATTEMPTS - 1
    for delay, attempt in zip(sleeps, range(len(sleeps))):
        assert 0 <= delay <= min(module.RETRY_CAP_SECONDS, module.RETRY_BASE_SECONDS * 2**attempt)


def test_retry_after_one_second_is_honored(monkeypatch):
    """A one-second Retry-After raises the jitter wait to the server window."""
    import qdrant_memory.remote_client as module

    sleeps, attempts = [], []

    async def sleep(delay):
        """Record the delay without waiting."""
        sleeps.append(delay)

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)

    def handler(_request):
        """Reject once with a one-second window, then commit the event."""
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(503, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"event_id": "turn-1", "status": "COMMITTED"})

    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(handler), **kwargs),
    )
    result = asyncio.run(send_event("https://memory.test/mcp", TOKEN, {"event_id": "turn-1"}))
    assert result["status"] == "COMMITTED"
    assert len(attempts) == 2
    assert len(sleeps) == 1
    assert sleeps[0] >= 1.0


def test_retry_after_parser_accepts_seconds_and_future_http_dates(monkeypatch):
    """Numeric seconds and future HTTP-dates convert; past or invalid values do not."""
    import qdrant_memory.remote_client as module

    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(module, "RETRY_WALL_CLOCK", lambda: now.timestamp())

    for value in ("0", "1", "60", " 2 "):
        assert module._parse_retry_after(value) == int(value)
    assert module._parse_retry_after("Thu, 01 Jan 2026 00:01:00 GMT") == 60
    assert module._parse_retry_after("Thu Jan  1 00:01:00 2026") == 60
    for value in (
        None,
        "",
        "Wed, 21 Oct 2015 07:28:00 GMT",
        "Thu, 01 Jan 2026 00:00:00 GMT",
        "not a date",
        "Wed, " + "x" * 70,
        "\u0663",
        "1" * 10,
        "-1",
        "1.5",
    ):
        assert module._parse_retry_after(value) is None


def test_slow_failure_is_left_to_the_durable_outbox(monkeypatch):
    """A 30-second timeout must not stack another 30-second attempt."""
    import qdrant_memory.remote_client as module

    sleeps, attempts, ticks = [], [], [0.0, 30.0]

    async def sleep(delay):
        """Record one backoff delay without waiting."""
        sleeps.append(delay)

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)
    monkeypatch.setattr(module, "RETRY_CLOCK", lambda: ticks.pop(0) if ticks else 30.0)

    async def slow_cut():
        """Fail after a timeout-sized wait."""
        attempts.append(1)
        raise httpx.ReadTimeout("synthetic")

    prepared = module._replay(slow_cut)
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(prepared)
    assert len(attempts) == 1
    assert sleeps == []
    assert remote_error(httpx.ReadTimeout("synthetic"))["retryable"] is True


def test_rate_limit_window_is_left_to_the_outbox(monkeypatch):
    """A 60-second Retry-After is not replayed after 0.2 seconds."""
    import qdrant_memory.remote_client as module

    attempts = []

    async def sleep(_delay):
        """Skip the backoff delay in the test."""
        raise AssertionError("a long Retry-After must not sleep and retry")

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)
    constructor = httpx.AsyncClient

    def limited(_request):
        """Answer with the saturation window that the gateway sends."""
        attempts.append(1)
        return httpx.Response(429, headers={"Retry-After": "60"})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(limited), **kwargs),
    )
    prepared = send_event("https://memory.test/mcp", TOKEN, {"event_id": "turn-1"})
    with pytest.raises(RemoteStatusError) as caught:
        asyncio.run(prepared)
    assert len(attempts) == 1
    assert remote_error(caught.value)["reason"] == "temporarily_unavailable"
    assert remote_error(caught.value)["retryable"] is True


def test_tool_path_rate_limit_keeps_the_server_window(monkeypatch):
    """A saturation answer on the tool path is retryable and keeps its delay."""
    constructor = HTTP.AsyncClient
    attempts = []

    def limited(_request):
        """Answer with the saturation window that the gateway sends."""
        attempts.append(1)
        return HTTP.Response(429, headers={"Retry-After": "60"})

    monkeypatch.setattr(
        HTTP,
        "AsyncClient",
        lambda **kwargs: constructor(transport=HTTP.MockTransport(limited), **kwargs),
    )

    async def check():
        await call_remote(
            "https://memory.test/mcp",
            TOKEN,
            "qdrant_memory_search",
            {"query": "cats"},
        )

    prepared = check()
    with pytest.raises(BaseExceptionGroup) as caught:
        asyncio.run(prepared)
    failure = remote_error(caught.value)
    assert failure["reason"] == "temporarily_unavailable"
    assert failure["retryable"] is True
    assert failure["retry_after"] == 60
    assert len(attempts) == 1


def test_control_error_stays_machine_readable_after_retries(monkeypatch):
    """A retryable control rejection is replayed, and a firm one is returned."""
    import qdrant_memory.remote_client as module

    bodies = [
        httpx.Response(503, json={"error": {"type": "OwnerEventError", "retryable": True}}),
        httpx.Response(400, json={"error": {"type": "KeyError", "retryable": False}}),
    ]
    attempts = []

    async def sleep(_delay):
        """Skip the backoff delay in the test."""
        return None

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)

    def handler(_request):
        """Serve the retryable rejection first, then the firm one."""
        attempts.append(1)
        return bodies[min(len(attempts), len(bodies)) - 1]

    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(handler), **kwargs),
    )
    result = asyncio.run(control_event("https://memory.test/mcp", TOKEN, "turn-1", "status"))
    assert result["error"]["type"] == "KeyError"
    assert result["error"]["reason"] == "business_error"
    assert result["error"]["retryable"] is False
    assert "hint" in result["error"]
    assert "replay" not in result["error"]
    assert len(attempts) == 2


def test_control_retry_after_60_is_left_to_the_outbox(monkeypatch):
    """A 60-second control window is returned without a local replay."""
    import qdrant_memory.remote_client as module

    attempts = []

    async def sleep(_delay):
        """Skip the backoff delay in the test."""
        return None

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)
    body = {"error": {"type": "OwnerEventError", "retryable": True}}

    def handler(_request):
        """Reject every attempt with a long Retry-After window."""
        attempts.append(1)
        return httpx.Response(503, headers={"Retry-After": "60"}, json=body)

    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(handler), **kwargs),
    )
    result = asyncio.run(control_event("https://memory.test/mcp", TOKEN, "turn-1", "status"))
    assert len(attempts) == 1
    assert result["error"]["reason"] == "temporarily_unavailable"
    assert result["error"]["retryable"] is True
    assert result["error"]["replay"] == "event_id"
    assert result["error"]["retry_after"] == 60


def test_exhausted_control_retry_names_the_event_to_replay(monkeypatch):
    """A retry budget that runs out still tells the caller which ID to resend."""
    import qdrant_memory.remote_client as module

    attempts = []

    async def sleep(_delay):
        """Skip the backoff delay in the test."""
        return None

    monkeypatch.setattr(module, "RETRY_SLEEP", sleep)
    body = {"error": {"type": "OwnerEventError", "retryable": True}}

    def handler(_request):
        """Keep rejecting so the adapter spends its whole retry budget."""
        attempts.append(1)
        return httpx.Response(503, json=body)

    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(handler), **kwargs),
    )
    result = asyncio.run(control_event("https://memory.test/mcp", TOKEN, "turn-1", "status"))
    assert len(attempts) == module.RETRY_ATTEMPTS
    assert result["error"]["reason"] == "temporarily_unavailable"
    assert result["error"]["retryable"] is True
    assert result["error"]["replay"] == "event_id"


def test_stdio_bridge_keeps_the_replay_envelope_for_a_terminal_group(monkeypatch):
    """A lost response must not reach the host as a non-retryable ExceptionGroup."""

    def lost(*_args, **_kwargs):
        """Raise the same terminal group anyio produces for a dropped response."""
        raise ExceptionGroup("lost response", [httpx.ReadError("peer reset")])

    monkeypatch.setattr(remote_client, "call_remote", lost)
    mutation = remote_client._invoke_remote(
        "https://memory.test/mcp", TOKEN, None, "qdrant_memory_add", {"text": "cats"}
    )
    assert mutation["error"]["reason"] == "outcome_unknown"
    assert mutation["error"]["retryable"] is True
    assert mutation["error"]["replay"] == "request_id"

    search = remote_client._invoke_remote(
        "https://memory.test/mcp", TOKEN, None, "qdrant_memory_search", {"query": "cats"}
    )
    assert search["error"]["reason"] == "outcome_unknown"
    assert search["error"]["retryable"] is True
    assert "replay" not in search["error"]


def test_stdio_bridge_reports_a_local_validation_failure_as_not_sent():
    """A rejected argument never reached the Owner and is not replayable."""
    result = remote_client._invoke_remote(
        "https://memory.test/mcp", TOKEN, None, "qdrant_memory_add", {}
    )
    error = result["error"]
    assert isinstance(error, dict)
    assert error["reason"] == "request_not_sent"
    assert error["sent"] is False
    assert error["retryable"] is False
    assert "replay" not in error
    assert "Missing memory tool arguments" in error["message"]


def test_stdio_bridge_does_not_swallow_grouped_base_exceptions(monkeypatch):
    """A group carrying KeyboardInterrupt must keep propagating."""

    def interrupted(*_args, **_kwargs):
        """Raise the base-exception group anyio can produce during shutdown."""
        raise BaseExceptionGroup("shutdown", [KeyboardInterrupt()])

    monkeypatch.setattr(remote_client, "call_remote", interrupted)
    with pytest.raises(BaseExceptionGroup):
        remote_client._invoke_remote(
            "https://memory.test/mcp", TOKEN, None, "qdrant_memory_add", {"text": "cats"}
        )


@pytest.mark.parametrize("status", [200, 429])
@pytest.mark.parametrize("encoded", [False, True])
def test_event_stream_is_bounded_before_decoding(monkeypatch, status, encoded):
    """Reject oversized or encoded receipts and preserve HTTP retry metadata."""
    constructor = httpx.AsyncClient
    closed = []

    class Receipt(httpx.AsyncByteStream):
        async def __aiter__(self):
            if encoded:
                raise AssertionError("Encoded body was consumed")
            yield b"1234"
            yield b"5"
            raise AssertionError("Read beyond the limit")

        async def aclose(self):
            closed.append(True)

    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        headers = {"Retry-After": "60"}
        if encoded:
            headers["Content-Encoding"] = "gzip"
        return httpx.Response(status, headers=headers, stream=Receipt())

    monkeypatch.setattr(remote_client, "MAX_EVENT_RESPONSE_BYTES", 4)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(handler), **kwargs),
    )
    request = send_event("https://memory.test/mcp", TOKEN, {"event_id": "one"})
    if status == 200:
        with pytest.raises(ValueError, match="encoding" if encoded else "size limit"):
            asyncio.run(request)
    else:
        with pytest.raises(RemoteStatusError) as caught:
            asyncio.run(request)
        assert caught.value.status_code == 429
        assert caught.value.retry_after == 60
    assert closed == [True]


def test_mcp_encoding_policy_preserves_status():
    """The SDK response hook rejects compression without losing authentication errors."""
    for status, expected in [(200, ValueError), (403, RemoteStatusError)]:
        response = HTTP.Response(status, headers={"Content-Encoding": "gzip"})
        with pytest.raises(expected):
            asyncio.run(remote_client._reject_unsafe_response(response))


@pytest.mark.parametrize("cancel", [True, False])
def test_event_deadline_closes_slow_receipt(monkeypatch, cancel):
    """A stalled body cannot outlive the request budget even without a read timeout."""
    constructor = httpx.AsyncClient
    closed = []

    class SlowReceipt(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            if cancel:
                raise asyncio.CancelledError
            await asyncio.sleep(5)
            raise AssertionError("Deadline was not enforced")

        async def aclose(self):
            closed.append(True)

    def handler(request):
        return httpx.Response(200, stream=SlowReceipt())

    monkeypatch.setattr(remote_client, "REQUEST_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: constructor(transport=httpx.MockTransport(handler), **kwargs),
    )
    request = send_event("https://memory.test/mcp", TOKEN, {"event_id": "one"}, retry=cancel)
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError) as caught:
        asyncio.run(request)
    if not cancel:
        assert remote_error(caught.value)["reason"] == "timeout"
        assert remote_error(caught.value)["retryable"] is True
    assert closed == [True]
