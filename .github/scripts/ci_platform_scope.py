#!/usr/bin/env python3
"""Classify whether a change needs native macOS qualification.

Pull-request workflows evaluate this policy from the trusted base commit so a
contributor cannot change the policy and skip native checks in the same pull
request. The policy fails closed when the changed-file set cannot be computed.
"""

from __future__ import annotations

import argparse
import fnmatch
import subprocess
import sys
from pathlib import Path

# Pull requests need macOS only for code whose behavior depends on the operating
# system: file and database locks, process signals, socket reuse, POSIX
# permissions, anchored paths and platform branches.
# Everything else is covered by Linux and Windows, then by the macOS job that
# runs on every push to main.
PROFILES: dict[str, tuple[str, ...]] = {
    "runtime-platform": (
        ".github/scripts/ci_platform_scope.py",
        ".github/workflows/platform-compat.yml",
        "qdrant_memory/codex_memory.py",
        "qdrant_memory/config_schema.py",
        "qdrant_memory/health.py",
        "qdrant_memory/ledger.py",
        "qdrant_memory/local_model.py",
        "qdrant_memory/managed_setup.py",
        "qdrant_memory/ownership.py",
        "qdrant_memory/policy_admin.py",
        "qdrant_memory/remote_gateway.py",
        "qdrant_memory/shared_security.py",
        "qdrant_memory/shared_service.py",
    ),
}


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _normalize(path: str) -> str:
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def classify(profile: str, files: list[str]) -> bool:
    """Return True when the changed files require native qualification."""
    if profile not in PROFILES:
        raise ValueError(f"unknown platform scope profile: {profile}")
    normalized = [_normalize(path) for path in files if path]
    if not normalized:
        return True
    return any(_matches(path, PROFILES[profile]) for path in normalized)


def _git_files(repo: Path, base: str, head: str) -> list[str]:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "diff",
            "--name-only",
            "--no-renames",
            f"{base}...{head}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    """Print whether changed files require native platform qualification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=sorted(PROFILES))
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--files", nargs="*")
    args = parser.parse_args(argv)
    try:
        if args.files is not None:
            files = list(args.files)
        else:
            if not args.base or not args.head:
                raise ValueError("both --base and --head are required")
            files = _git_files(Path(args.repo), args.base, args.head)
        needed = classify(args.profile, files)
    except Exception as exc:  # noqa: BLE001 - fail closed on policy errors
        print(f"platform scope classification failed: {exc}", file=sys.stderr)
        needed = True
    print("true" if needed else "false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
