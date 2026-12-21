#!/usr/bin/env python3
"""Keep HTTP identity and body-size policy in one shared helper.

Runtime and evaluation HTTP clients must not copy Content-Encoding checks,
raw-body iterators, or private response-size constants. Those copies drifted
across call sites after the shared helper landed. Call
``qdrant_memory.http_response`` instead:

* ``require_identity`` before reading a body the SDK owns
* ``read_identity_bytes`` / ``aread_identity_bytes`` for a bounded raw body
* ``read_identity_json`` / ``aread_identity_json`` for bounded JSON
* ``iter_identity_raw`` / ``aiter_identity_raw`` when streaming to disk

Usage: ``python3 scripts/check_http_response_policy.py [repo root]``.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

POLICY_MODULE = Path("qdrant_memory/http_response.py")
CHECKER = Path("scripts/check_http_response_policy.py")
SCAN_ROOTS = (Path("qdrant_memory"), Path("scripts"))
RAW_READERS = frozenset({"iter_raw", "aiter_raw"})
FIX = (
    "use qdrant_memory.http_response "
    "(require_identity, read_identity_bytes, read_identity_json, "
    "or the async/stream variants) instead of copying the HTTP response policy"
)


class Failure(Exception):
    """The tree copies HTTP response policy outside the shared helper."""


def _is_encoding_header(value):
    """Return whether a string constant names the Content-Encoding header."""
    return isinstance(value, str) and value.casefold() == "content-encoding"


def _private_limit_name(name):
    """Return whether a name is a private per-client HTTP body limit."""
    return name.startswith("_MAX_") and name.endswith("_RESPONSE_BYTES")


def _scan_file(path, relative):
    """Yield policy violations in one Python source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and _is_encoding_header(node.value):
            yield (
                f"{relative}:{node.lineno}: Content-Encoding checks belong in "
                f"{POLICY_MODULE.as_posix()}; {FIX}"
            )
        elif isinstance(node, ast.Attribute) and node.attr in RAW_READERS:
            yield (
                f"{relative}:{node.lineno}: {node.attr}() belongs in "
                f"{POLICY_MODULE.as_posix()}; {FIX}"
            )
        elif isinstance(node, ast.Attribute) and _private_limit_name(node.attr):
            yield (
                f"{relative}:{node.lineno}: {node.attr} is private; import the "
                f"public limit from {POLICY_MODULE.as_posix()} or keep the "
                f"constant local to its client"
            )
        elif isinstance(node, ast.Name) and _private_limit_name(node.id):
            # Defining or using the private name inside its own client is fine.
            # Importing it into another module is the copied-limit mistake.
            continue
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported = alias.name
                if _private_limit_name(imported):
                    yield (
                        f"{relative}:{node.lineno}: import of private {imported}; "
                        f"use the public limit from {POLICY_MODULE.as_posix()}"
                    )


def check(root):
    """Raise Failure when production or evaluation code copies the HTTP policy."""
    root = Path(root)
    problems = []
    allowed = {(root / POLICY_MODULE).resolve(), (root / CHECKER).resolve()}
    for scan_root in SCAN_ROOTS:
        directory = root / scan_root
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.py")):
            if path.resolve() in allowed:
                continue
            relative = path.relative_to(root)
            problems.extend(_scan_file(path, relative))
    if problems:
        raise Failure("\n".join(problems))


def main(argv):
    """Check the repository root named on the command line, or the default tree."""
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1]
    try:
        check(root)
    except Failure as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
