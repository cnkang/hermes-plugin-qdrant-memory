"""Keep the Runtime 0.8.1 release metadata and safety notes aligned."""

import tomllib
from pathlib import Path

from qdrant_memory.version import VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_release_metadata_uses_the_081_notes_and_both_manifests():
    """Keep package, lockfile and native manifest versions synchronized."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    locked_packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]

    assert project["version"] == VERSION == "0.8.1"
    assert project["readme"] == "docs/releases/0.8.1.md"
    assert any(
        package["name"] == "hermes-plugin-qdrant-memory" and package["version"] == "0.8.1"
        for package in locked_packages
    )
    assert "version: 0.8.1" in (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "version: 0.8.1" in (ROOT / "qdrant_memory/plugin.yaml").read_text(encoding="utf-8")


def test_080_notes_distinguish_the_legacy_and_isolated_stdio_contracts():
    """Do not force standalone-only dependencies into the native environment."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["requires-python"] == ">=3.11"
    assert project["optional-dependencies"]["mcp"] == ["mcp>=1.30,<3"]
    for name in ("0.8.0.md", "0.8.0.zh-CN.md"):
        notes = (ROOT / "docs/releases" / name).read_text(encoding="utf-8")
        for boundary in (
            "hermes-plugin-qdrant-memory[mcp]==0.8.0",
            "mcp>=1.30,<3",
            "mcp>=2.3,<3",
            "httpx2>=2.18.1,<3",
            "python -I -m qdrant_memory.modern_mcp --home",
            "llm.mode: runtime-local",
            "embedding.mode: plugin",
            "SNYK-PYTHON-HTTPX-23352778",
            "Accept-Encoding: identity",
            "httpx-snyk-23352778-decision.md",
            "4 MiB",
            ">=1.0.1",
            "3.15t",
            "not_run",
        ):
            assert boundary in notes, name
