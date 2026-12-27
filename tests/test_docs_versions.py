"""Regression tests for documentation and distribution version drift."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_docs_versions", ROOT / "scripts" / "check_docs_versions.py"
)
assert SPEC and SPEC.loader
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


@pytest.fixture
def checkout(tmp_path):
    """Copy the files inspected by the documentation checker into a temporary tree."""
    files = set(CHECKER.ACTIVE_DOCS) | {
        "docs/distribution-versions.json",
        "docs/distribution-versions.md",
        "pyproject.toml",
        "plugin.yaml",
        "qdrant_memory/plugin.yaml",
        "qdrant_memory/version.py",
        "uv.lock",
        "CHANGELOG.md",
        "scripts/demo.sh",
    }
    data = json.loads((ROOT / "docs/distribution-versions.json").read_text(encoding="utf-8"))
    files.add(f"docs/releases/{data['runtime']['version']}.md")
    for name in files:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    return tmp_path


def _data(root):
    """Load the recorded distribution versions from a test checkout."""
    return json.loads((root / "docs/distribution-versions.json").read_text(encoding="utf-8"))


def _replace(root, name, old, new):
    """Change a test document and fail if the intended source text is absent."""
    path = root / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_current_documentation_matches_recorded_distributions(checkout):
    """The checked-in current documentation agrees with the recorded distributions."""
    assert CHECKER.check(checkout) == []


@pytest.mark.parametrize(
    ("name", "kind", "expected"),
    [
        ("README.md", "readme", "release notice"),
        ("docs/standalone.md", "runtime", "Runtime install pins"),
        ("INSTALL.md", "mcp", "MCP install pins"),
        ("README.zh-CN.md", "translation", "shell commands differ"),
        ("CHANGELOG.md", "candidate", "labeled as unpublished"),
        ("INSTALL.md", "wording", "described as unpublished"),
        ("docs/distribution-versions.json", "launcher", "dsh_bundle Runtime differs"),
    ],
)
def test_detects_documentation_drift(checkout, name, kind, expected):
    """Each type of stale or inconsistent documentation produces a useful error."""
    data = _data(checkout)
    version = data["runtime"]["version"]
    if kind == "readme":
        _replace(checkout, name, f"> **Runtime {version}**", "> **Runtime 0.0.1**")
    elif kind == "runtime":
        _replace(checkout, name, f"[mcp]=={version}", "[mcp]==0.0.1")
    elif kind == "mcp":
        _replace(
            checkout,
            name,
            f"qdrant-memory-mcp=={data['mcp']['version']}",
            "qdrant-memory-mcp==0.0.1",
        )
    elif kind == "translation":
        path = checkout / name
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text + "\n```sh\nhermes plugins remove qdrant-memory\n```\n", encoding="utf-8"
        )
    elif kind == "candidate":
        _replace(checkout, name, f"## {version}", f"## {version} (candidate)")
    elif kind == "wording":
        path = checkout / name
        path.write_text(
            path.read_text(encoding="utf-8") + f"\nThe {version} candidate is available.\n",
            encoding="utf-8",
        )
    elif kind == "launcher":
        data["dsh_bundle"]["runtime"] = "0.0.1"
        (checkout / name).write_text(json.dumps(data), encoding="utf-8")
    errors = CHECKER.check(checkout)
    assert any(expected in error for error in errors), errors


def test_compares_optional_hermes_catalog(checkout, tmp_path_factory):
    """An explicitly supplied Hermes checkout must contain the recorded Catalog pin."""
    data = _data(checkout)["hermes_catalog"]
    host = tmp_path_factory.mktemp("hermes")
    catalog = host / "plugin-catalog" / "qdrant-memory.yaml"
    catalog.parent.mkdir()
    catalog.write_text(
        f'name: qdrant-memory\nsha: {data["commit"]}\nversion: "{data["version"]}"\n',
        encoding="utf-8",
    )
    assert CHECKER.check(checkout, host) == []
    catalog.write_text(f'sha: {"0" * 40}\nversion: "0.0.1"\n', encoding="utf-8")
    errors = CHECKER.check(checkout, host)
    assert len([error for error in errors if "Hermes Catalog" in error]) == 2


def test_historical_records_are_not_rewritten_or_rejected(checkout):
    """Historical validation records may retain versions and candidate wording."""
    history = checkout / "docs" / "validation.md"
    version = _data(checkout)["runtime"]["version"]
    history.write_text(
        f"The {version} candidate used hermes-plugin-qdrant-memory[mcp]==0.0.1.\n",
        encoding="utf-8",
    )
    assert CHECKER.check(checkout) == []
