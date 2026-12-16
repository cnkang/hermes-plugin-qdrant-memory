"""Opt-in SDK 2.x stdio server for a dedicated virtual environment."""

import argparse
import re
import sys
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .http_profile import isolated_stdio_transport


class ModernMCPEnvironmentError(RuntimeError):
    """The independent launcher did not meet its transport contract."""


def _require_version(distribution, floor):
    required = ".".join(map(str, floor))
    problem = f"isolated MCP requires {distribution}>={required},<3 (final release)"
    try:
        installed = version(distribution)
    except PackageNotFoundError:
        raise ModernMCPEnvironmentError(problem) from None
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:\.post[0-9]+)?", installed)
    if not match or not floor <= tuple(map(int, match.groups())) < (3, 0, 0):
        raise ModernMCPEnvironmentError(problem)


def _load_transport():
    try:
        http = import_module("httpx2")
        import_module("mcp.server.stdio")
    except ImportError:
        raise ModernMCPEnvironmentError("isolated MCP dependencies could not be imported") from None
    return http


def main(argv=None):
    """Serve only MCP, with no fallback or profile access on dependency failure."""
    parser = argparse.ArgumentParser(prog="python -I -m qdrant_memory.modern_mcp")
    parser.add_argument("--home", type=Path, required=True, help="Explicit standalone MCP profile")
    parser.add_argument("command", nargs="?", choices=["mcp"], default="mcp")
    args = parser.parse_args(argv)
    try:
        if not sys.flags.isolated or sys.prefix == sys.base_prefix:
            raise ModernMCPEnvironmentError(
                "run with the dedicated virtual environment's Python and -I"
            )
        _require_version("httpx2", (2, 18, 1))
        _require_version("mcp", (2, 3, 0))
        transport = _load_transport()
    except ModernMCPEnvironmentError as exc:
        print(f"qdrant-memory modern MCP: {exc}", file=sys.stderr, flush=True)
        return 2

    from .standalone import main as standalone_main

    with isolated_stdio_transport(transport):
        return standalone_main(["--home", str(args.home), "mcp"])


if __name__ == "__main__":
    raise SystemExit(main())
