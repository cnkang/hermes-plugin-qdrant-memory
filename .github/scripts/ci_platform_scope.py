#!/usr/bin/env python3
"""Classify whether a change needs native platform qualification.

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
from typing import Any

PROFILES: dict[str, dict[str, Any]] = {
    "runtime-platform": {
        "mode": "conservative",
        "safe": (
            "docs/**",
            "README*",
            "CHANGELOG*",
            "CONTRIBUTING*",
            "LICENSE*",
            "SECURITY*",
            "AGENTS.md",
            "scripts/evaluate*.py",
            "tests/quality/**",
            "tests/test_quality_*.py",
            "qdrant_memory/context_budget.py",
            "qdrant_memory/credential_detector.py",
            "qdrant_memory/dedupe.py",
            "qdrant_memory/extraction.py",
            "qdrant_memory/percentiles.py",
            "qdrant_memory/policy_admin.py",
            "qdrant_memory/quality_metrics.py",
            "qdrant_memory/strategy.py",
        ),
        "native": (),
    },
    "runtime-embedding": {
        "mode": "sensitive-only",
        "safe": (),
        "native": (
            "pyproject.toml",
            "requirements*.txt",
            "uv.lock",
            "plugin.yaml",
            "qdrant_memory/plugin.yaml",
            "qdrant_memory/embedding.py",
            "qdrant_memory/local_embedding.py",
            "qdrant_memory/local_model.py",
            "qdrant_memory/provider.py",
            "qdrant_memory/runtime.py",
            "qdrant_memory/managed_setup.py",
            "qdrant_memory/cli.py",
            "qdrant_memory/config.py",
            "qdrant_memory/config_schema.py",
            "qdrant_memory/standalone.py",
            "tests/local_model/**",
            "tests/test_local_embedding*.py",
            "tests/test_local_model*.py",
            "tests/standalone/test_managed_setup.py",
            "scripts/start_quality_ollama.sh",
            ".github/workflows/**",
            ".github/scripts/**",
        ),
    },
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
    config = PROFILES[profile]
    if config["mode"] == "sensitive-only":
        return any(_matches(path, config["native"]) for path in normalized)
    if any(_matches(path, config["native"]) for path in normalized):
        return True
    return not all(_matches(path, config["safe"]) for path in normalized)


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
