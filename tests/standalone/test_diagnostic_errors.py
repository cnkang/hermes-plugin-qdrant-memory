"""Sanitized, consistent CLI errors and discoverable command help."""

import argparse
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from qdrant_memory import cli, standalone

PRIVATE = "SYNTH_PRIVATE_DIAGNOSTIC_MARKER"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    """Create a disposable profile backed by a local embedding fixture."""
    state = {"fail": False}

    class Handler(BaseHTTPRequestHandler):
        """Serve synthetic embeddings or a private error response."""

        def do_POST(self):
            """Return embeddings unless the fixture is configured to fail."""
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 503 if state["fail"] else 200
            value = (
                {"error": PRIVATE}
                if state["fail"]
                else {"embeddings": [[1.0, 0.0, 0.0] for _ in body["input"]]}
            )
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            """Suppress fixture access logs."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    home = tmp_path / "profile"
    home.mkdir()
    cfg = {
        "embedding": {
            "dimensions": 3,
            "model": "fixture",
            "base_url": f"http://127.0.0.1:{server.server_port}",
        }
    }
    (home / "qdrant-memory.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(cli, "active_home", lambda: home)
    original_run = cli.run

    def run_without_host(args, home=None, **kwargs):
        """Use the disposable profile configuration without requiring a Hermes host."""
        kwargs.setdefault("config_loader", standalone.load_standalone_config)
        kwargs.setdefault("secret_reader", os.environ.get)
        return original_run(args, home, **kwargs)

    monkeypatch.setattr(cli, "run", run_without_host)
    try:
        yield home, cfg, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def invoke(home, entry, command, capsys):
    """Run one command through either public CLI error boundary."""
    capsys.readouterr()
    if entry == "standalone":
        code = standalone.main(["--home", str(home), command])
    else:
        parser = argparse.ArgumentParser()
        cli.register_cli(parser)
        code = cli.main(parser.parse_args([command]))
    output = capsys.readouterr()
    return code, output


def closed_port():
    """Return a local port with no listening service."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize("entry", ["standalone", "hermes"])
def test_initialization_errors_share_recovery_details(profile, capsys, entry):
    """Report the same actionable errors before initialization and on repeated init."""
    home, _, _ = profile
    code, output = invoke(home, entry, "doctor", capsys)
    assert code == 1
    error = json.loads(output.out)["error"]
    assert error["code"] == "collection_not_initialized"
    assert "init" in error["message"]
    assert not (home / "qdrant-memory" / "state.db").exists()

    assert standalone.main(["--home", str(home), "init"]) == 0
    code, output = invoke(home, entry, "init", capsys)
    assert code == 1
    error = json.loads(output.out)["error"]
    assert error["code"] == "existing_collection_choice_required"
    assert "--existing use" in error["message"]


@pytest.mark.parametrize("entry", ["standalone", "hermes"])
@pytest.mark.parametrize("command", ["doctor", "stats", "verify"])
@pytest.mark.parametrize("failure", ["embedding", "embedding-503", "qdrant"])
def test_unreachable_service_is_identified_without_private_data(
    profile, capsys, entry, command, failure
):
    """Identify the unavailable service and preserve the profile during failed checks."""
    home, cfg, state = profile
    assert standalone.main(["--home", str(home), "init"]) == 0
    assert standalone.main(["--home", str(home), "add", "--text", PRIVATE]) == 0
    port = closed_port()
    if failure == "embedding":
        cfg["embedding"]["base_url"] = f"http://127.0.0.1:{port}"
    elif failure == "embedding-503":
        state["fail"] = True
    else:
        cfg["qdrant"] = {
            "mode": "server",
            "url": f"http://127.0.0.1:{port}",
            "timeout_seconds": 1,
        }
    (home / "qdrant-memory.json").write_text(json.dumps(cfg))

    def snapshot():
        """Read persisted files, excluding SQLite's transient shared-memory index."""
        return {
            str(p.relative_to(home)): p.read_bytes()
            for p in home.rglob("*")
            if p.is_file()
            and not p.name.endswith("-shm")
            and not (p.name.endswith("-wal") and p.stat().st_size == 0)
        }

    before = snapshot()

    code, output = invoke(home, entry, command, capsys)
    assert code == 1
    error = json.loads(output.out)["error"]
    service = "qdrant" if failure == "qdrant" else "embedding"
    assert error["service"] == service
    assert error["code"] == f"{service}_unavailable"
    assert error["retryable"] is True
    assert f"rerun {command}" in error["message"]
    combined = output.out + output.err
    assert PRIVATE not in combined
    assert "127.0.0.1" not in combined
    assert str(port) not in combined
    if entry == "standalone":
        assert json.loads(output.err) == {"error": error}

    assert snapshot() == before


@pytest.mark.parametrize("command", ["mcp", "shared-mcp", "remote-mcp"])
def test_mcp_startup_error_keeps_stdout_clean(profile, capsys, monkeypatch, command):
    """Send enriched MCP startup errors only to stderr."""
    home, _, _ = profile

    def fail(*args, **kwargs):
        """Raise a known initialization failure during MCP startup."""
        raise cli.CollectionNotInitializedError(PRIVATE)

    monkeypatch.setattr(standalone, "_immediate_command", fail)
    args = ["--home", str(home), command]
    if command != "mcp":
        args += ["--url", "https://example.invalid"]
    assert standalone.main(args) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err)["error"]["code"] == "collection_not_initialized"
    assert PRIVATE not in output.err


def test_unknown_errors_remain_sanitized(profile, capsys, monkeypatch):
    """Keep unknown failures generic without exposing exception text."""

    def fail(*args, **kwargs):
        """Raise an unclassified transport error."""
        raise httpx.ConnectError(PRIVATE)

    monkeypatch.setattr(standalone, "_result_command", fail)
    home, _, _ = profile
    code, output = invoke(home, "standalone", "doctor", capsys)
    assert code == 1
    assert json.loads(output.out) == {"error": {"type": "ConnectError", "retryable": True}}
    assert PRIVATE not in output.out + output.err


@pytest.mark.parametrize("entry", ["standalone", "hermes"])
def test_existing_commands_have_help_descriptions(entry, capsys):
    """Describe every shared maintenance command without opening a profile."""
    if entry == "standalone":
        parser = standalone.parser()
    else:
        parser = argparse.ArgumentParser()
        cli.register_cli(parser)
    commands = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    descriptions = {action.dest: action.help for action in commands._choices_actions}
    for name in ("status", "init", "stats", "doctor", "verify", "retry", "migrate"):
        assert descriptions[name]
        with pytest.raises(SystemExit) as exit_info:
            parser.parse_args([name, "--help"])
        assert exit_info.value.code == 0
        assert descriptions[name] in " ".join(capsys.readouterr().out.split())
    if entry == "standalone":
        assert "--home" in parser.format_help()
        assert "Profile directory" in parser.format_help()
