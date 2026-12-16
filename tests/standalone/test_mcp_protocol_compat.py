"""MCP SDK 2.x server acceptance for legacy and modern protocol clients."""

import asyncio
import json
import queue
import subprocess
import sys
import threading
import time

import pytest
from mcp import Client, StdioServerParameters

from .test_standalone import command
from .test_standalone import profile as standalone_profile

TOOLS = {
    "qdrant_memory_search",
    "qdrant_memory_add",
    "qdrant_memory_update",
    "qdrant_memory_delete",
}
LEGACY_VERSIONS = {"2025-03-26", "2025-06-18", "2025-11-25"}
MODERN_VERSION = "2026-07-28"


@pytest.fixture
def profile(tmp_path):
    """Use the disposable embedded profile and local embedding fixture."""
    yield from standalone_profile.__wrapped__(tmp_path)


class RawStdioClient:
    """Speak newline-delimited JSON-RPC without importing the MCP SDK."""

    def __init__(self, home, env, error_path):
        """Launch the installed CLI stdio server and record stderr separately."""
        self.error_path = error_path
        self.error_file = error_path.open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "qdrant_memory.standalone",
                "--home",
                str(home),
                "mcp",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.error_file,
            text=True,
            bufsize=1,
            cwd=str(home),
            env=env,
        )
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        """Queue protocol lines and signal EOF without shared selectors."""
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, payload):
        """Write one complete JSON-RPC frame."""
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()

    def notify(self, method, params=None):
        """Send one notification without a response identifier."""
        self.send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, request_id, method, params=None, timeout=15):
        """Wait for one matching JSON-RPC result and surface server failures."""
        self.send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }
        )
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                line = self.lines.get(timeout=remaining)
            except queue.Empty:
                break
            if line is None:
                break
            message = json.loads(line)
            if message.get("id") == request_id:
                assert "error" not in message, message
                return message["result"]
        self.error_file.flush()
        diagnostic = self.error_path.read_text(encoding="utf-8")[-1000:]
        raise AssertionError(
            f"stdio server returned no response for {method}; stderr={diagnostic!r}"
        )

    def close(self):
        """Close stdin, wait for the session to drain and reap the child."""
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
            raise
        finally:
            self.reader.join(timeout=5)
            if self.process.stdout is not None:
                self.process.stdout.close()
            self.error_file.close()


def tool_payload(result):
    """Decode one tools/call text envelope from a raw protocol response."""
    return result.get("isError") is True, json.loads(result["content"][0]["text"])


def test_legacy_protocol_fixture_handshake_tools_crud_errors_and_restart(profile):
    """A raw legacy client exercises the complete four-tool lifecycle and restart."""
    home, env = profile
    command(profile, "init")
    error_path = home / "raw-stdio.err"
    client = RawStdioClient(home, env, error_path)
    try:
        initialized = client.request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "legacy-protocol-fixture", "version": "1"},
            },
        )
        assert initialized["protocolVersion"] == "2025-11-25"
        assert initialized["serverInfo"]["name"] == "qdrant-memory"
        client.notify("notifications/initialized")
        tools = client.request(2, "tools/list")["tools"]
        assert {tool["name"] for tool in tools} == TOOLS
        assert all(tool["inputSchema"]["additionalProperties"] is False for tool in tools)

        is_error, added = tool_payload(
            client.request(
                3,
                "tools/call",
                {"name": "qdrant_memory_add", "arguments": {"text": "Legacy protocol fact"}},
            )
        )
        assert is_error is False
        assert added["action"] == "ADD"
        memory_id = added["id"]
        is_error, found = tool_payload(
            client.request(
                4,
                "tools/call",
                {
                    "name": "qdrant_memory_search",
                    "arguments": {"query": "Legacy protocol fact"},
                },
            )
        )
        assert is_error is False
        assert memory_id in {row["id"] for row in found["memories"]}
        is_error, updated = tool_payload(
            client.request(
                5,
                "tools/call",
                {
                    "name": "qdrant_memory_update",
                    "arguments": {"id": memory_id, "text": "Legacy protocol update"},
                },
            )
        )
        assert is_error is False
        assert updated["action"] == "UPDATE"
        is_error, error = tool_payload(
            client.request(
                6,
                "tools/call",
                {
                    "name": "qdrant_memory_add",
                    "arguments": {"text": {"secret": "must-not-leak"}},
                },
            )
        )
        assert is_error is True
        assert error["error"]["type"] == "ValueError"
        is_error, removed = tool_payload(
            client.request(
                7,
                "tools/call",
                {"name": "qdrant_memory_delete", "arguments": {"id": memory_id}},
            )
        )
        assert is_error is False
        assert removed["action"] == "DELETE"
    finally:
        client.close()

    restarted = RawStdioClient(home, env, error_path)
    try:
        initialized = restarted.request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "legacy-protocol-fixture", "version": "1"},
            },
        )
        assert initialized["protocolVersion"] == "2025-11-25"
        restarted.notify("notifications/initialized")
        is_error, found = tool_payload(
            restarted.request(
                2,
                "tools/call",
                {
                    "name": "qdrant_memory_search",
                    "arguments": {"query": "Legacy protocol update"},
                },
            )
        )
        assert is_error is False
        assert found["memories"] == []
    finally:
        restarted.close()


@pytest.mark.parametrize(
    ("mode", "expected_versions"),
    [
        ("legacy", LEGACY_VERSIONS),
        (MODERN_VERSION, {MODERN_VERSION}),
        ("auto", {MODERN_VERSION}),
    ],
)
def test_sdk2_client_negotiates_legacy_and_modern_protocols(profile, mode, expected_versions):
    """The SDK 2.x client connects through both protocol eras to the real stdio server."""
    home, env = profile
    command(profile, "init")

    async def check():
        """Initialize, discover tools and perform one write/read exchange."""
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "qdrant_memory.standalone", "--home", str(home), "mcp"],
            env=env,
            cwd=str(home),
        )
        async with Client(parameters, mode=mode) as client:
            assert client.protocol_version in expected_versions
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == TOOLS
            added = await client.call_tool(
                "qdrant_memory_add", {"text": f"SDK2 {mode} durable fact"}
            )
            assert added.model_dump(by_alias=True)["isError"] is False
            value = json.loads(added.content[0].text)
            assert value["action"] == "ADD"
            found = await client.call_tool(
                "qdrant_memory_search", {"query": f"SDK2 {mode} durable fact"}
            )
            assert found.model_dump(by_alias=True)["isError"] is False
            assert value["id"] in {
                row["id"] for row in json.loads(found.content[0].text)["memories"]
            }

    asyncio.run(check())
