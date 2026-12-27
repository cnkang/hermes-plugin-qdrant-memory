"""Check current installation documentation against recorded public distributions."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACTIVE_DOCS = (
    "README.md",
    "README.zh-CN.md",
    "INSTALL.md",
    "docs/standalone.md",
    "docs/mcp.md",
    "docs/local-embedding.md",
    "docs/configuration.md",
    "docs/upgrade.md",
    "docs/upgrade.zh-CN.md",
    "docs/shared-memory/README.md",
    "docs/shared-memory/README.zh-CN.md",
    "docs/shared-memory/remote-owner.md",
)
VERSION = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?"


def _read(root: Path, name: str) -> str:
    """Read a UTF-8 repository file."""
    return (root / name).read_text(encoding="utf-8")


def _manifest(text: str, key: str) -> str:
    """Read a top-level scalar from a plugin manifest without requiring PyYAML."""
    match = re.search(rf"^{re.escape(key)}:\s*[\"']?([^\"'\n#]+?)[\"']?\s*$", text, re.M)
    return match.group(1).strip() if match else ""


def _release(version: str) -> tuple[int, ...]:
    """Return the numeric release portion of a version for ordering."""
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    if not match:
        raise ValueError(f"invalid version: {version}")
    return tuple(int(part) for part in match.groups())


def _shell_blocks(text: str) -> list[str]:
    """Extract shell command blocks for bilingual comparison."""
    return [block.strip() for block in re.findall(r"```(?:sh|bash)\n(.*?)```", text, re.S)]


def check(root: Path = ROOT, hermes: Path | None = None) -> list[str]:
    """Return documentation drift errors for current files and optional Hermes catalog."""
    data = json.loads(_read(root, "docs/distribution-versions.json"))
    runtime = data["runtime"]
    version = runtime["version"]
    catalog = data["hermes_catalog"]
    errors: list[str] = []

    def require(name: str, condition: bool, message: str) -> None:
        """Record a failed check with its source file."""
        if not condition:
            errors.append(f"{name}: {message}")

    project = tomllib.loads(_read(root, "pyproject.toml"))["project"]
    source = project["version"]
    plugin = _read(root, "plugin.yaml")
    require(
        "qdrant_memory/plugin.yaml",
        plugin == _read(root, "qdrant_memory/plugin.yaml"),
        "packaged plugin manifest differs from plugin.yaml",
    )
    require(
        "plugin.yaml",
        _manifest(plugin, "version") == source,
        f"manifest version differs from pyproject.toml {source}",
    )
    module = re.search(r'^VERSION\s*=\s*"([^"]+)"', _read(root, "qdrant_memory/version.py"), re.M)
    require(
        "qdrant_memory/version.py",
        bool(module and module.group(1) == source),
        f"module version differs from pyproject.toml {source}",
    )
    lock = tomllib.loads(_read(root, "uv.lock"))
    locked = [p["version"] for p in lock.get("package", []) if p.get("name") == project["name"]]
    require("uv.lock", locked == [source], f"locked Runtime versions {locked}, expected {source}")

    changelog = _read(root, "CHANGELOG.md")
    headings = re.findall(r"^## (.+)$", changelog, re.M)
    published_heading = next(
        (h for h in headings if re.match(rf"{re.escape(version)}(?:\s|$)", h)), None
    )
    require("CHANGELOG.md", published_heading is not None, f"missing published {version}")
    if published_heading is not None:
        require(
            "CHANGELOG.md",
            not re.search(r"candidate|unpublished|unreleased|draft|候选", published_heading, re.I),
            f"published {version} is labeled as unpublished",
        )
    require(
        "pyproject.toml",
        _release(source) >= _release(version),
        f"source version {source} is older than published {version}",
    )
    if _release(source) > _release(version):
        require(
            "CHANGELOG.md",
            any(re.match(rf"{re.escape(source)}(?:\s|$)", h) for h in headings)
            or "Unreleased" in headings,
            f"source candidate {source} needs a changelog entry",
        )
    require(
        "plugin.yaml",
        source != version
        or _manifest(plugin, "requires_hermes") == f">={runtime['requires_hermes']}",
        "Hermes minimum differs from the published Runtime record",
    )
    notes = root / "docs" / "releases" / f"{version}.md"
    require("docs/releases", notes.is_file(), f"missing release notes for {version}")

    for name in ("README.md", "README.zh-CN.md"):
        text = _read(root, name)
        notice = re.findall(r"^> \*\*Runtime ([^*]+)\*\*", text, re.M)
        require(name, notice == [version], f"release notice {notice}, expected {version}")
        require(
            name,
            f"docs/releases/{version}.md" in text or f"docs/releases/{version}.zh-CN.md" in text,
            f"missing link to {version} release notes",
        )
        require(name, runtime["requires_hermes"] in text, "missing Hermes minimum version")
        require(
            name, data["hermes"]["latest_stable"] in text, "missing latest stable Hermes version"
        )

    guide = _read(root, "INSTALL.md")
    english, separator, chinese = guide.partition("\n## 中文\n")
    require("INSTALL.md", bool(separator), "missing Chinese installation section")
    for label, text, phrases in (
        (
            "English",
            english,
            (
                f"Catalog installs Runtime {catalog['version']}",
                f"latest published Runtime is {version}",
            ),
        ),
        (
            "Chinese",
            chinese,
            (
                f"Catalog 安装 Runtime {catalog['version']}",
                f"最新已发布 Runtime 是 {version}",
            ),
        ),
    ):
        normalized = " ".join(text.split())
        for phrase in (
            *phrases,
            runtime["commit"],
            catalog["commit"],
            runtime["requires_hermes"],
            f"qdrant-memory-mcp=={data['mcp']['version']}",
        ):
            require(f"INSTALL.md ({label})", phrase in normalized, f"missing {phrase}")
        refs = re.findall(
            r"hermes plugins install https://github\.com/cnkang/hermes-plugin-qdrant-memory"
            r" --ref ([0-9a-f]+)",
            text,
        )
        require(
            f"INSTALL.md ({label})",
            refs == [runtime["commit"]],
            f"direct installation refs {refs}, expected {runtime['commit']}",
        )

    for first, second in (
        ("README.md", "README.zh-CN.md"),
        ("INSTALL.md English", "INSTALL.md Chinese"),
    ):
        if first.startswith("INSTALL.md"):
            a, b = english, chinese
        else:
            a, b = _read(root, first), _read(root, second)
        require(second, _shell_blocks(a) == _shell_blocks(b), f"shell commands differ from {first}")
        if not first.startswith("INSTALL.md"):
            require(
                second,
                len(re.findall(r"^## ", a, re.M)) == len(re.findall(r"^## ", b, re.M)),
                f"section count differs from {first}",
            )

    bundle = data["dsh_bundle"]
    for name in ACTIVE_DOCS:
        text = _read(root, name)
        normalized = " ".join(text.split())
        for found in re.findall(
            rf"hermes-plugin-qdrant-memory(?:\[[^\]]+\])?==({VERSION})", normalized
        ):
            require(name, found == version, f"Runtime install pins {found}, expected {version}")
        for found in re.findall(rf"qdrant-memory-mcp==({VERSION})", normalized):
            require(
                name,
                found == data["mcp"]["version"],
                f"MCP install pins {found}, expected {data['mcp']['version']}",
            )
        for found in re.findall(rf"dsh-bundle-v({VERSION})", normalized):
            require(
                name,
                found == bundle["version"],
                f"DSH Bundle link uses {found}, expected {bundle['version']}",
            )
        for published in (version, data["mcp"]["version"], bundle["version"]):
            escaped = re.escape(published)
            stale = re.search(
                rf"(?<![\d.]){escaped}`?\]?(?:\([^)]*\))?\s+"
                r"(?:candidate\b|is not (?:yet )?(?:a )?public|is unpublished|is not yet published)"
                rf"|(?<![\d.]){escaped}`?\]?(?:\([^)]*\))?\s*(?:候选版|尚未公开发布|尚未发布)",
                normalized,
                re.I,
            )
            require(
                name,
                stale is None,
                f"published version {published} is described as unpublished: "
                f"{stale.group(0) if stale else ''}",
            )

    for name in ("docs/shared-memory/README.md", "docs/shared-memory/README.zh-CN.md"):
        text = _read(root, name)
        for expected in (bundle["version"], bundle["launcher"], bundle["runtime"]):
            require(name, expected in text, f"missing DSH distribution version {expected}")

    for name, entry in (
        ("dsh_bundle", bundle),
        ("workbuddy", data["workbuddy"]),
    ):
        launcher = entry["launcher"]
        require(
            "docs/distribution-versions.json",
            data["launchers"].get(launcher) == entry["runtime"],
            f"{name} Runtime differs from Launcher {launcher}",
        )
    require(
        "docs/distribution-versions.json",
        data["launcher"] in data["launchers"],
        "current Launcher has no Runtime record",
    )

    distribution = _read(root, "docs/distribution-versions.md")
    rows = [line for line in distribution.splitlines() if line.startswith("|")]
    table_entries = (
        ("Runtime on PyPI", [version, runtime["commit"]]),
        ("Hermes Plugin Catalog", [catalog["version"], catalog["commit"]]),
        ("MCP distribution", [data["mcp"]["version"], data["mcp"]["runtime"]]),
        ("Launcher on npm", [data["launcher"], data["launchers"].get(data["launcher"], "")]),
        ("DSH Bundle", [bundle["version"], bundle["launcher"], bundle["runtime"]]),
        ("Codex marketplace plugin", list(data["codex_plugin"].values())),
        (
            "WorkBuddy Connector",
            [data["workbuddy"][k] for k in ("version", "launcher", "runtime", "skill")],
        ),
        ("Skills snapshot", list(data["skills"].values())),
    )
    for label, expected_values in table_entries:
        row = next((line for line in rows if line.startswith(f"| [{label}]")), "")
        for expected in expected_values:
            require(
                "docs/distribution-versions.md",
                expected in row,
                f"{label} row is missing {expected}",
            )
    draft = data["workbuddy"].get("draft")
    if draft:
        require(
            "docs/distribution-versions.md",
            re.search(rf"WorkBuddy {re.escape(draft)}:.*draft", distribution) is not None,
            f"WorkBuddy {draft} must remain identified as a draft",
        )

    demo = _read(root, "scripts/demo.sh")
    require(
        "scripts/demo.sh",
        f"RUNTIME_RELEASE_REF:-v{version}" in demo
        and f"RUNTIME_RELEASE_COMMIT:-{runtime['commit']}" in demo,
        "demo defaults differ from the published Runtime",
    )

    if hermes is not None:
        path = hermes / "plugin-catalog" / "qdrant-memory.yaml"
        actual = path.read_text(encoding="utf-8")
        for key, field in (("version", "version"), ("sha", "commit")):
            found = _manifest(actual, key)
            require(
                str(path),
                found == catalog[field],
                f"Hermes Catalog {key} is {found}, recorded {catalog[field]}",
            )
    return errors


def main() -> int:
    """Run the offline documentation check and print any errors."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--hermes", type=Path, help="Hermes checkout whose bundled Catalog should match the record"
    )
    args = parser.parse_args()
    errors = check(args.root, args.hermes)
    for error in errors:
        print(error)
    if not errors:
        print("Documentation versions are consistent")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
