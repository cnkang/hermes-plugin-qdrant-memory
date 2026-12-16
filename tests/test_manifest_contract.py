"""Keep directory and packaged Hermes manifest metadata aligned with the project."""

import tomllib
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATHS = (ROOT / "plugin.yaml", ROOT / "qdrant_memory/plugin.yaml")


def test_manifests_declare_v2_metadata_and_match_runtime_dependencies():
    """Verify both supported manifests declare v2 metadata and project dependencies."""
    yaml = YAML(typ="safe")
    manifests = [yaml.load(path.read_text(encoding="utf-8")) for path in MANIFEST_PATHS]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert manifests[0] == manifests[1]
    manifest = manifests[0]
    from qdrant_memory.version import VERSION

    assert str(manifest["version"]) == project["version"] == VERSION
    assert manifest["manifest_version"] == 2
    assert manifest["requires_hermes"] == ">=0.21.5"
    assert manifest["author"] == "Kang Liu"
    assert manifest["license"] == "MIT"
    assert manifest["homepage"] == "https://github.com/cnkang/hermes-plugin-qdrant-memory"
    assert manifest["tags"] == ["memory", "qdrant", "vector-search"]
    # Hermes prepares manifest dependencies, not the wheel's optional extras.
    # Native Owner remote_port needs both MCP and the ASGI server on every host.
    assert manifest["python_dependencies"] == (
        project["dependencies"] + project["optional-dependencies"]["remote"]
    )
    assert manifest["provides_hooks"] == []
    assert "hooks" not in manifest


def test_hermes_manifest_parser_surfaces_v2_metadata():
    """Verify Hermes parses the published v2 metadata and dependencies."""
    from hermes_cli.plugins_manifest import parse_manifest_file

    parsed = parse_manifest_file(MANIFEST_PATHS[0], ROOT, "project", "")

    assert parsed is not None
    assert parsed.manifest_version == 2
    assert parsed.requires_hermes == ">=0.21.5"
    assert parsed.author == "Kang Liu"
    assert parsed.license == "MIT"
    assert parsed.homepage == "https://github.com/cnkang/hermes-plugin-qdrant-memory"
    assert parsed.tags == ["memory", "qdrant", "vector-search"]
    assert parsed.python_dependencies == [
        "qdrant-client>=1.15,<2",
        "httpx2>=2.18.1,<3",
        "portalocker>=3.2,<4",
        "jsonschema>=4.23,<5",
        "pywin32>=311,<313; sys_platform == 'win32'",
        "mcp>=2.3,<3",
        "uvicorn>=0.35,<1",
    ]
    assert parsed.provides_hooks == []
