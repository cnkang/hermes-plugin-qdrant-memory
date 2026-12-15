"""HTTPS MCP-to-MCP adapter for provisioned, independent service credentials."""

import json
import math
import os
import random
import ssl
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib.metadata import version
from urllib.parse import urlsplit

from .credential_detector import (
    CredentialContentError,
    detach_arguments,
    reject_credential_content,
)
from .mcp_server import create_tool_server
from .shared_service import shared_schemas
from .tools import validate_arguments

REQUEST_TIMEOUT_SECONDS = 30
MAX_EVENT_RESPONSE_BYTES = 8 * 1024 * 1024

# In-process replay budget. Only a failure that returns inside the fast-failure
# window is replayed here; a caller's durable outbox owns longer outages.
RETRY_ATTEMPTS = 3
RETRY_WINDOW_SECONDS = 5.0
RETRY_BASE_SECONDS = 0.2
RETRY_CAP_SECONDS = 1.0
RETRY_AFTER_MAX_DIGITS = 9
RETRY_AFTER_MAX_DATE_CHARS = 64
RETRY_WALL_CLOCK = time.time

RETRYABLE_REASONS = frozenset(
    {"timeout", "unreachable", "outcome_unknown", "temporarily_unavailable"}
)
RETRYABLE_STATUSES = frozenset({408, 429, 502, 503, 504})


def validate_endpoint(url):
    """Require one explicit HTTPS MCP endpoint with no credential-bearing URL parts."""
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.path == "/mcp"
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or 0 < parsed.port <= 65535)
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ValueError("Remote endpoint must be an HTTPS /mcp URL without credentials")
    return url


def http_module():
    """Match the official SDK's HTTP client type without changing the Runtime client."""
    if int(version("mcp").split(".")[0]) >= 2:
        import httpx2

        return httpx2
    import httpx

    return httpx


class RemoteRequestNotSent(ValueError):
    """A local request check failed before anything reached the Owner."""


class RemoteStatusError(RuntimeError):
    """A lifecycle response carried a rejection status and no usable result."""

    def __init__(self, status, *, error_type=None, retryable=None, retry_after=None):
        """Keep the status code and one machine type, never the remote body."""
        if retryable is None and status is not None:
            retryable = status in RETRYABLE_STATUSES
        details = []
        if status is not None:
            details.append(f"HTTP {status}")
        if retryable is not None:
            details.append(f"retryable={str(retryable).lower()}")
        if retry_after is not None:
            details.append(f"retry_after={retry_after}s")
        message = "Owner lifecycle request was rejected"
        if details:
            message += f" ({', '.join(details)})"
        super().__init__(message)
        self.status_code = status
        self.error_type = error_type
        self.retryable = retryable
        self.retry_after = retry_after


def _control_error(body):
    """Retain a small machine vocabulary, never remote message/body fields."""
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None
    code = error.get("type")
    if code not in (
        "KeyError",
        "ValueError",
        "PermissionError",
        "SharedRecoveryRequiredError",
        "TypeError",
    ):
        code = "OwnerEventError"
    return {"error": {"type": code, "retryable": error.get("retryable") is True}}


def _machine_failure(error_type, retryable, retry_after=None):
    """Return one full envelope for a machine-readable Owner rejection."""
    if error_type == "SharedRecoveryRequiredError":
        reason = "recovery_required"
    elif retryable is True:
        reason = "temporarily_unavailable"
    else:
        reason = "business_error"
    result = {
        "type": error_type,
        "reason": reason,
        "retryable": reason in RETRYABLE_REASONS,
        "hint": HINTS[reason],
    }
    if result["retryable"]:
        result["replay"] = "event_id"
        if retry_after is not None:
            result["retry_after"] = retry_after
    return result


def _require_identity(response):
    """Refuse encoded responses before the HTTP client or SDK reads them."""
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise ValueError("Unsupported Owner response encoding")


async def _response_body(response):
    """Read one bounded lifecycle receipt or rejection without decoding content."""
    _require_identity(response)
    body = bytearray()
    if response.is_stream_consumed:  # Pre-buffered responses from custom transports.
        if len(response.content) > MAX_EVENT_RESPONSE_BYTES:
            raise ValueError("Owner response exceeds the size limit")
        body = response.content
    else:
        async for chunk in response.aiter_raw():
            if len(chunk) > MAX_EVENT_RESPONSE_BYTES - len(body):
                raise ValueError("Owner response exceeds the size limit")
            body.extend(chunk)
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        pass
    raise ValueError("Invalid Owner response JSON")


def _parse_retry_after(value):
    """Convert a bounded decimal or HTTP-date Retry-After value to seconds."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        if not value.isascii() or len(value) > RETRY_AFTER_MAX_DIGITS:
            return None
        return int(value)
    if len(value) > RETRY_AFTER_MAX_DATE_CHARS:
        return None
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        now = datetime.fromtimestamp(RETRY_WALL_CLOCK(), UTC)
        remaining = (when - now).total_seconds()
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    if remaining <= 0:
        return None
    return math.ceil(remaining)


async def _event_request(url, token, body, *, ca_file, path):
    """Post one event body over the verified, non-redirecting transport."""
    import anyio
    import httpx

    validate_endpoint(url)
    if not isinstance(token, str) or not 32 <= len(token) <= 1000 or not token.isascii():
        raise ValueError("A provisioned service credential is required")
    context = ssl.create_default_context(cafile=ca_file)
    async with httpx.AsyncClient(
        verify=context,
        trust_env=False,
        follow_redirects=False,
        timeout=REQUEST_TIMEOUT_SECONDS,
    ) as client:
        with anyio.fail_after(REQUEST_TIMEOUT_SECONDS):
            async with client.stream(
                "POST",
                url.removesuffix("/mcp") + path,
                headers={"Authorization": "Bearer " + token, "Accept-Encoding": "identity"},
                json=body,
            ) as response:
                if response.status_code == 200:
                    return await _response_body(response)
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                # A malformed rejection must not erase status or retry pacing.
                try:
                    error = _control_error(await _response_body(response))
                except ValueError:
                    error = None
        if error is not None:
            raise RemoteStatusError(
                response.status_code,
                error_type=error["error"]["type"],
                retryable=error["error"]["retryable"],
                retry_after=retry_after,
            )
        raise RemoteStatusError(response.status_code, retry_after=retry_after)


async def _retry_sleep(delay):
    """Sleep between replay attempts without holding a transport open."""
    import anyio

    await anyio.sleep(delay)


RETRY_SLEEP = _retry_sleep
RETRY_CLOCK = time.monotonic


async def _replay(send, *, sleep=None, clock=None):
    """Replay one idempotent request while the failure is fast and retryable.

    The caller must pass the same request identity on every attempt. The Owner
    keys tool mutations by ``request_id`` and lifecycle events by ``event_id``,
    so a replayed request converges on the first receipt instead of adding a
    second record. A slow failure is not replayed here: the caller's durable
    outbox owns that delay, and an in-process retry would double the outage.
    """
    sleep = sleep or RETRY_SLEEP
    clock = clock or RETRY_CLOCK
    for attempt in range(RETRY_ATTEMPTS):
        started = clock()
        try:
            return await send()
        except Exception as exc:
            elapsed = clock() - started
            failure = remote_error(exc)
            if (
                not failure["retryable"]
                or attempt + 1 == RETRY_ATTEMPTS
                or elapsed > RETRY_WINDOW_SECONDS
                or (failure.get("retry_after") or 0) > RETRY_CAP_SECONDS
            ):
                raise
            cap = min(RETRY_CAP_SECONDS, RETRY_BASE_SECONDS * 2**attempt)
            delay = random.uniform(0, cap)
            retry_after = failure.get("retry_after")
            if retry_after is not None:
                delay = max(delay, retry_after)
            await sleep(delay)


async def send_event(url, token, event, *, ca_file=None, retry=True):
    """Acknowledge only a committed write or an explicitly cancelled raw event.

    A retry replays the same event ID, so a lost response cannot add a second
    event or a second memory.

    Set ``retry=False`` when the caller owns retry pacing and deadlines.
    """
    try:
        # Detach before screening so a mutable caller event cannot replace a clean
        # payload after validation while connection setup or retry delay runs.
        event = detach_arguments(event)
        reject_credential_content(event)
    except CredentialContentError as exc:
        raise RemoteRequestNotSent(str(exc)) from exc
    if retry:
        result = await _replay(
            lambda: _event_request(url, token, event, ca_file=ca_file, path="/events")
        )
    else:
        result = await _event_request(url, token, event, ca_file=ca_file, path="/events")
    if not isinstance(result, dict) or result.get("status") not in (
        "COMMITTED",
        "CANCELLED",
        "QUARANTINED",
    ):
        raise RuntimeError("Owner lifecycle is not committed; retain the event for retry")
    return result


async def control_event(url, token, event_id, action, *, ca_file=None):
    """Inspect, retry or cancel a device's own event without widening its authority."""
    if (
        action not in ("status", "retry", "cancel")
        or not isinstance(event_id, str)
        or not 0 < len(event_id) <= 128
    ):
        raise ValueError("Invalid lifecycle control")
    try:
        result = await _replay(
            lambda: _event_request(
                url,
                token,
                {"action": action, "event_id": event_id},
                ca_file=ca_file,
                path="/events/manage",
            )
        )
    except RemoteStatusError as exc:
        if exc.error_type is None:
            raise
        # Keep the same envelope as every other client failure. The Owner type
        # is more useful to an operator than the local exception class.
        return {"error": _machine_failure(exc.error_type, exc.retryable, exc.retry_after)}
    error = _control_error(result)
    if error is not None:
        return {"error": _machine_failure(error["error"]["type"], error["error"]["retryable"])}
    if not isinstance(result, dict) or not isinstance(result.get("status"), str):
        raise ValueError("Invalid lifecycle control response")
    return result


async def _reject_unsafe_response(response):
    """Keep the HTTP status that the SDK may hide in a later stream error.

    A redirect and a credential rejection are final. A saturation answer is
    transient, so it keeps its own delay for the caller's outbox.
    """
    if 300 <= response.status_code < 400:
        error = PermissionError(
            f"Remote MCP redirects are forbidden (HTTP {response.status_code}, retryable=false)"
        )
        error.status_code = response.status_code
        raise error
    if response.status_code in (401, 403):
        raise RemoteStatusError(response.status_code)
    if response.status_code in RETRYABLE_STATUSES:
        raise RemoteStatusError(
            response.status_code,
            retryable=True,
            retry_after=_parse_retry_after(response.headers.get("Retry-After")),
        )
    _require_identity(response)


def _tool_value(result):
    """Return one validated Owner payload, or fail on an unusable MCP result."""
    if not result.content or not hasattr(result.content[0], "text"):
        raise ValueError("Invalid remote MCP result")
    value = json.loads(result.content[0].text)
    if not isinstance(value, dict):
        raise ValueError("Invalid remote MCP result")
    error = value.get("error")
    if isinstance(error, dict) and error.get("type") == "SharedRecoveryRequiredError":
        # Runtime 0.6.0 Owners do not include a reason in tool error envelopes.
        # Treat the typed recovery gate as terminal and actionable without
        # replaying a mutation before operator recovery.
        error = {**error, "reason": "recovery_required", "retryable": False}
        value = {**value, "error": error}
    if isinstance(error, dict) and error.get("retryable") is True:
        # The Owner itself reported a transient failure, so this
        # request may not have reached its ledger entry yet.
        raise RemoteStatusError(
            None,
            error_type=error.get("type"),
            retryable=True,
        )
    return value


async def call_remote(url, token, name, arguments, *, ca_file=None, retry=True):
    """Use official protocol negotiation and preserve Owner receipt/error semantics.

    A retry replays the same arguments. Every shared mutation carries a
    ``request_id``, and the Owner returns the stored receipt for a repeat, so an
    interrupted response cannot duplicate a memory.

    Set ``retry=False`` when the caller owns retry pacing and deadlines.
    """
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    try:
        # Detach before validation and credential screening. The same snapshot is
        # the only object passed to session.call_tool across connection setup and
        # retries, so a later mutation of the caller-owned mapping cannot bypass
        # the check.
        arguments = detach_arguments(arguments)
        validate_endpoint(url)
        validate_arguments(name, arguments, shared_schemas())
        if name in {"qdrant_memory_add", "qdrant_memory_update"}:
            reject_credential_content(arguments["text"])
        elif name in {"qdrant_memory_search", "qdrant_memory_delete"}:
            reject_credential_content(arguments)
        if not isinstance(token, str) or not 32 <= len(token) <= 1000 or not token.isascii():
            raise ValueError("A provisioned service credential is required")
    except ValueError as exc:
        # These checks run before the HTTP client exists, so the Owner never
        # saw the request; the caller must not treat it as a replayable
        # transport failure.
        raise RemoteRequestNotSent(str(exc)) from exc
    http = http_module()
    context = ssl.create_default_context(cafile=ca_file)

    async def request():
        async with (
            http.AsyncClient(
                verify=context,
                trust_env=False,
                follow_redirects=False,
                timeout=REQUEST_TIMEOUT_SECONDS,
                headers={"Authorization": "Bearer " + token, "Accept-Encoding": "identity"},
                event_hooks={"response": [_reject_unsafe_response]},
            ) as client,
            streamable_http_client(url, http_client=client) as streams,
            ClientSession(streams[0], streams[1]) as session,
        ):
            await session.initialize()
            return _tool_value(await session.call_tool(name, arguments))

    return await _replay(request) if retry else await request()


HINTS = {
    "tls_verification_failed": "Trust the Owner CA file with --ca-file; never disable verification.",
    "tls_failed": "Check the Owner certificate chain and the TLS listener.",
    "authentication_rejected": "Rotate or reissue the device credential; confirm the Owner policy.",
    "recovery_required": "The Owner keeps this request; finish operator recovery, then replay the same ID.",
    "unreachable": "Confirm the Owner address, listener and network path; replay the same request ID.",
    "timeout": "Confirm the Owner is responsive, then replay the same request ID.",
    "outcome_unknown": "Replay the same request ID; the Owner returns the original receipt.",
    "temporarily_unavailable": "Retry the same request ID after a short delay.",
    "protocol_error": "Confirm the endpoint ends in /mcp and serves the expected MCP version.",
    "business_error": "Read the Owner error type; the request reached the Owner.",
}


def _exception_leaves(exc, limit=64):
    """Flatten nested exception groups so one transport leaf is not hidden."""
    leaves, pending = [], [exc]
    while pending and len(leaves) < limit:
        node = pending.pop(0)
        if isinstance(node, BaseExceptionGroup) and node.exceptions:
            pending.extend(node.exceptions)
        else:
            leaves.append(node)
    return leaves or [exc]


def _exception_chain(exc, limit=8):
    """Follow cause and context links without looping on a self reference."""
    chain, node = [], exc
    while node is not None and node not in chain and len(chain) < limit:
        chain.append(node)
        node = node.__cause__ or node.__context__
    return chain


def _transport_types(name):
    """Collect one exception class from each supported HTTP client module."""
    modules = []
    try:
        import httpx

        modules.append(httpx)
    except ImportError:  # pragma: no cover - httpx ships with the remote extra
        return ()
    try:
        alternate = http_module()
    except ImportError:  # the optional MCP transport is not installed
        alternate = None
    if alternate is not None and alternate is not httpx:
        modules.append(alternate)
    return tuple(getattr(module, name, ()) for module in modules)


def _status_from(item):
    """Return an HTTP status carried directly or by a wrapped response."""
    status = getattr(item, "status_code", None)
    if status is None:
        status = getattr(getattr(item, "response", None), "status_code", None)
    return status


def _failure_facts(chain):
    """Collect status, Owner machine type, retry verdict and delay from the chain."""
    status, error_type = None, None
    owner_retry, retry_after = None, None
    for item in chain:
        if retry_after is None:
            retry_after = getattr(item, "retry_after", None)
        if status is None:
            status = _status_from(item)
        if isinstance(item, RemoteStatusError) and item.error_type is not None:
            error_type = error_type or item.error_type
            owner_retry = item.retryable if owner_retry is None else owner_retry
    return status, error_type, owner_retry, retry_after


def _owner_reason(status, error_type, owner_retry):
    """Map an explicit Owner verdict or HTTP status to one stable reason."""
    if error_type == "SharedRecoveryRequiredError":
        return "recovery_required"
    if status in (401, 403):
        return "authentication_rejected"
    if owner_retry is True or (owner_retry is None and status in RETRYABLE_STATUSES):
        return "temporarily_unavailable"
    if status is not None and 300 <= status < 400:
        return "protocol_error"
    if status is not None:
        return "business_error"
    if error_type is not None:
        return "business_error"
    return None


def _transport_reason(leaves):
    """Classify a failure that carried no HTTP status and no Owner machine type."""
    if any(isinstance(leaf, PermissionError) for leaf in leaves):
        return "protocol_error"
    if any(
        isinstance(leaf, _transport_types("RemoteProtocolError"))
        or isinstance(leaf, _transport_types("ReadError"))
        or isinstance(leaf, _transport_types("WriteError"))
        or isinstance(leaf, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError))
        for leaf in leaves
    ):
        return "outcome_unknown"
    if any(_stream_closed(leaf) for leaf in leaves):
        return "outcome_unknown"
    if any(
        isinstance(leaf, _transport_types("ConnectError"))
        or isinstance(leaf, _transport_types("ConnectTimeout"))
        for leaf in leaves
    ):
        return "unreachable"
    if any(
        isinstance(leaf, _transport_types("TimeoutException") + (TimeoutError,)) for leaf in leaves
    ):
        return "timeout"
    if any(isinstance(leaf, ConnectionError) for leaf in leaves):
        return "unreachable"
    if any(
        type(leaf).__name__ in {"McpError", "MCPError", "BrokenResourceError"} for leaf in leaves
    ):
        return "protocol_error"
    return "remote_error"


def remote_error(exc, replay=None):
    """Return a stable transport diagnostic without remote text or credentials.

    ``reason`` is the only thing a caller should branch on. ``retryable`` means
    the request can be replayed with its original request ID or event ID, and
    ``replay`` names that ID field so the caller cannot invent a second one.
    """
    leaves = _exception_leaves(exc)
    chain = [item for leaf in leaves for item in _exception_chain(leaf)]
    status, error_type, owner_retry, retry_after = _failure_facts(chain)
    reason = "remote_error"
    try:
        if any(isinstance(item, ssl.SSLCertVerificationError) for item in chain):
            reason = "tls_verification_failed"
        elif any(isinstance(item, ssl.SSLError) for item in chain):
            reason = "tls_failed"
        else:
            reason = _owner_reason(status, error_type, owner_retry) or _transport_reason(leaves)
    except ImportError:  # pragma: no cover - httpx ships with the remote extra
        pass
    result = {
        "type": type(leaves[0]).__name__,
        "reason": reason,
        "retryable": reason in RETRYABLE_REASONS,
        "hint": HINTS.get(reason, "Inspect the Owner log with the correlation identifier."),
    }
    if status is not None:
        result["status_code"] = status
    if result["retryable"]:
        if replay is not None:
            result["replay"] = replay
        if retry_after is not None:
            result["retry_after"] = retry_after
    return result


def _stream_closed(exc):
    """Recognise an interrupted MCP stream without importing anyio at module load."""
    try:
        import anyio

        if isinstance(
            exc,
            (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream),
        ):
            return True
    except (ImportError, AttributeError):  # pragma: no cover - anyio ships with MCP
        pass
    # SDK 1.x names the class McpError and SDK 2.x names it MCPError.
    if type(exc).__name__ not in {"McpError", "MCPError"}:
        return False
    error = getattr(exc, "error", None)
    code = getattr(error, "code", None)
    if code is None:
        code = getattr(exc, "code", None)
    try:
        from mcp.types import CONNECTION_CLOSED

        return code == CONNECTION_CLOSED
    except ImportError:  # pragma: no cover - MCP is optional
        return code == -32000


def _invoke_remote(url, token, ca_file, name, arguments):
    """Run one tool call and translate a terminal failure into the replay envelope."""
    import anyio

    async def request():
        return await call_remote(url, token, name, arguments, ca_file=ca_file)

    try:
        return anyio.run(request)
    except Exception as exc:
        local = next(
            (leaf for leaf in _exception_leaves(exc) if isinstance(leaf, RemoteRequestNotSent)),
            None,
        )
        if local is not None:
            return {
                "error": {
                    "type": type(local).__name__,
                    "reason": "request_not_sent",
                    "retryable": False,
                    "sent": False,
                    "message": str(local),
                    "hint": "Correct the tool arguments; the Owner did not receive this request.",
                }
            }
        # ExceptionGroup already subclasses Exception. Catching the wider
        # BaseExceptionGroup would swallow grouped KeyboardInterrupt/SystemExit.
        # The generic MCP tool wrapper would serialize an ExceptionGroup as
        # retryable=false. Keep the same envelope the CLI path returns so a
        # committed mutation whose response was lost can be replayed.
        replay = None if name == "qdrant_memory_search" else "request_id"
        return {"error": remote_error(exc, replay=replay)}


def serve_mcp(url, token_env, *, ca_file=None):
    """Bridge local stdio MCP to HTTPS MCP without storage or database credentials."""
    import anyio
    from mcp.server.stdio import stdio_server

    validate_endpoint(url)
    token = os.environ.get(token_env, "").strip()
    if not 32 <= len(token) <= 1000:
        raise ValueError("Remote service credential environment variable is missing")

    def invoke(name, arguments):
        return _invoke_remote(url, token, ca_file, name, arguments)

    server = create_tool_server(shared_schemas, invoke)

    async def run():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)
