"""Thin local service client and stdio MCP bridge; never opens storage or embeds."""

import os
import re

import httpx

from .credential_detector import detach_arguments, reject_credential_content
from .http_response import MAX_SHARED_RESPONSE_BYTES, parse_json, read_identity_bytes
from .shared_protocol import validate_loopback_url
from .shared_service import shared_schemas
from .tools import validate_arguments

MAX_RESPONSE_BYTES = MAX_SHARED_RESPONSE_BYTES


def _collect_bounded(response):
    """Read a hard-capped body without decoding, so compression cannot expand it."""
    return read_identity_bytes(
        response,
        max_bytes=MAX_RESPONSE_BYTES,
        encoding_error="Shared service response uses unsupported content encoding",
        size_error="Shared service response too large",
    )


def _screen_tool_arguments(name, arguments):
    """Reject recognized credentials before any Owner or embedding request leaves."""
    if name in {"qdrant_memory_add", "qdrant_memory_update"}:
        reject_credential_content(arguments.get("text"))
    elif name == "qdrant_memory_search":
        reject_credential_content(arguments)
    elif name == "qdrant_memory_delete":
        reject_credential_content(arguments)


def call(url, token, name, arguments, *, timeout=120):
    """Call only a literal loopback address with no redirects or environment proxies."""
    # Convert at the trust boundary: only a bounded numeric port can vary;
    # neither an untrusted URL string nor its host/path reaches HTTPX.
    port = validate_loopback_url(url)
    endpoint = httpx.URL("http://127.0.0.1/v1/tool", port=port)
    if not isinstance(token, str) or len(token) < 32:
        raise ValueError("A high-entropy shared credential is required")
    # Detach before screening so a caller-owned mapping cannot change after the
    # check and still ride the same request body to the Owner.
    arguments = detach_arguments(arguments)
    try:
        validate_arguments(name, arguments, shared_schemas())
    except ValueError:
        # This is a local contract failure, not a transport error.
        return {"error": {"type": "ValueError", "retryable": False}}
    _screen_tool_arguments(name, arguments)
    with (
        httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout) as client,
        client.stream(
            "POST",
            endpoint,
            headers={
                "Authorization": "Bearer " + token,
                # No compression on the loopback boundary: the size cap must see real bytes.
                "Accept-Encoding": "identity",
            },
            json={"name": name, "arguments": arguments},
        ) as response,
    ):
        raw = _collect_bounded(response)
        result = parse_json(raw, error="Shared service response is not valid JSON")
        if not isinstance(result, dict):
            raise ValueError("Shared service response is not a JSON object")
        if response.status_code != 200:
            envelope = result.get("error")
            envelope = envelope if isinstance(envelope, dict) else {}
            code = envelope.get("type", "SharedClientError")
            code = (
                code
                if isinstance(code, str) and re.fullmatch(r"[A-Za-z]+Error", code)
                else "SharedClientError"
            )
            # Preserve machine-readable conflicts without reflecting remote error messages.
            return {
                "error": {
                    "type": code,
                    "retryable": envelope.get("retryable") is True,
                }
            }
        return result


def serve_mcp(url, token_env):
    """Expose official stdio MCP while delegating authority to the local owner."""
    import anyio
    from mcp.server.stdio import stdio_server

    from .mcp_server import create_server

    token = os.environ.get(token_env, "").strip()
    if len(token) < 32:
        raise ValueError("Shared credential environment variable is missing")
    server = create_server(
        None,
        tool_schemas=shared_schemas,
        invoke_tool=lambda name, arguments: call(url, token, name, arguments),
    )

    async def run():
        """Keep protocol stdout isolated from the service API."""
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)
