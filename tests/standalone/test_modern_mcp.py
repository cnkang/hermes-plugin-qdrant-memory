"""Opt-in startup fails closed and keeps the legacy transport unchanged."""

import sys
from types import SimpleNamespace

import httpx
import pytest

from qdrant_memory import modern_mcp
from qdrant_memory.http_profile import client_module, isolated_stdio_transport
from qdrant_memory.retry import retryable


@pytest.mark.parametrize(
    ("installed", "allowed"),
    [
        ("2.15.1", False),
        ("2.18.1", False),
        ("2.18.2rc1", False),
        ("2.18.2", True),
        ("2.18.2.post1", True),
        ("2.19.0", True),
        ("3.0.0", False),
        ("٢.١٨.٢", False),
        ("2.18.2.post١", False),
    ],
)
def test_floor_rejects_old_and_unqualified_versions(monkeypatch, installed, allowed):
    """Only final supported versions satisfy the isolated contract."""
    monkeypatch.setattr(modern_mcp, "version", lambda name: installed)
    if allowed:
        modern_mcp._require_version("httpx2", (2, 18, 2))
    else:
        with pytest.raises(modern_mcp.ModernMCPEnvironmentError, match="httpx2"):
            modern_mcp._require_version("httpx2", (2, 18, 2))


def test_unqualified_process_does_not_open_a_profile(tmp_path, capsys, monkeypatch):
    """A process without isolated Python cannot opt itself in."""
    home = tmp_path / "must-not-be-created"
    monkeypatch.setattr(
        modern_mcp, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=0), stderr=sys.stderr)
    )
    assert modern_mcp.main(["--home", str(home)]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "-I" in captured.err
    assert not home.exists()
    assert client_module() is httpx


@pytest.mark.parametrize(("dependency", "installed"), [("mcp", "2.0.0"), ("httpx2", None)])
def test_dependency_failure_precedes_profile_io(
    tmp_path, monkeypatch, capsys, dependency, installed
):
    """An old or missing dependency cannot open a profile or fall back."""
    home = tmp_path / "must-not-be-created"
    monkeypatch.setattr(
        modern_mcp,
        "sys",
        SimpleNamespace(
            flags=SimpleNamespace(isolated=1),
            prefix="isolated",
            base_prefix="base",
            stderr=sys.stderr,
        ),
    )

    def candidate_version(name):
        if name != dependency:
            return "2.18.2" if name == "httpx2" else "2.3.0"
        if installed is None:
            raise modern_mcp.PackageNotFoundError(name)
        return installed

    monkeypatch.setattr(modern_mcp, "version", candidate_version)
    assert modern_mcp.main(["--home", str(home)]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert dependency in captured.err
    assert not home.exists()


def test_explicit_transport_is_scoped_and_legacy_errors_remain_retryable():
    """The scoped transport handles its own errors and preserves legacy errors."""

    class ModernTransportError(Exception):
        pass

    modern = SimpleNamespace(TransportError=ModernTransportError)
    assert client_module() is httpx
    with isolated_stdio_transport(modern):
        assert client_module() is modern
        assert retryable(ModernTransportError())
        assert retryable(httpx.ConnectError("legacy Qdrant transport"))
    assert client_module() is httpx
    assert not retryable(ModernTransportError())


def test_qualified_launch_uses_shared_stdio_and_restores_transport(tmp_path, monkeypatch):
    """The experimental entry only delegates to the fixed-scope stdio command."""
    from qdrant_memory import standalone

    monkeypatch.setattr(
        modern_mcp,
        "sys",
        SimpleNamespace(
            flags=SimpleNamespace(isolated=1),
            prefix="isolated",
            base_prefix="base",
            stderr=sys.stderr,
        ),
    )
    selected = SimpleNamespace()
    monkeypatch.setattr(modern_mcp, "_load_transport", lambda: selected)
    monkeypatch.setattr(
        modern_mcp, "version", lambda name: "2.18.2" if name == "httpx2" else "2.3.0"
    )

    def shared_main(args):
        assert args == ["--home", str(tmp_path), "mcp"]
        assert client_module() is selected
        return 7

    monkeypatch.setattr(standalone, "main", shared_main)
    assert modern_mcp.main(["--home", str(tmp_path)]) == 7
    assert client_module() is httpx


def test_transport_import_requires_both_modules(monkeypatch):
    """SDK import failures remain sanitized and never choose legacy HTTPX."""
    transport = SimpleNamespace()
    observed = []

    def load(name):
        observed.append(name)
        if name == "httpx2":
            return transport
        raise ImportError("private import diagnostic")

    monkeypatch.setattr(modern_mcp, "import_module", load)
    with pytest.raises(modern_mcp.ModernMCPEnvironmentError, match="could not be imported") as exc:
        modern_mcp._load_transport()
    assert observed == ["httpx2", "mcp.server.stdio"]
    assert "private import diagnostic" not in str(exc.value)

    monkeypatch.setattr(modern_mcp, "import_module", lambda name: transport)
    assert modern_mcp._load_transport() is transport
