"""Require the built Runtime archives to contain only their declared files."""

import argparse
import stat
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def runtime_files():
    """List the Runtime's Python sources and its packaged Native manifest."""
    files = (ROOT / "qdrant_memory").rglob("*.py")
    return {p.relative_to(ROOT).as_posix() for p in files} | {"qdrant_memory/plugin.yaml"}


def require_layout(names, expected, archive):
    """Reject undeclared, missing, or duplicate file entries."""
    actual = set(names)
    if actual != expected or len(actual) != len(names):
        raise SystemExit(
            f"{archive}: unexpected or duplicate archive contents; "
            f"unexpected={sorted(actual - expected)}, missing={sorted(expected - actual)}, "
            f"duplicates={len(names) - len(actual)}"
        )


def wheel_layout(path, expected, source_files):
    """Check wheel paths and confirm packaged source bytes match the checkout."""
    with zipfile.ZipFile(path) as wheel:
        entries = [entry for entry in wheel.infolist() if not entry.is_dir()]
        require_layout([entry.filename for entry in entries], expected, path.name)
        if any(
            stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG) for entry in entries
        ):
            raise SystemExit(f"{path.name}: non-regular wheel archive member")
        for name in source_files:
            if wheel.read(name) != (ROOT / name).read_bytes():
                raise SystemExit(f"{path.name}: source bytes differ for {name}")


def source_layout(path, expected, prefix, source_files):
    """Inspect the source archive without extracting it."""
    with tarfile.open(path, "r:gz") as source:
        entries = [entry for entry in source if not entry.isdir()]
        require_layout([entry.name for entry in entries], expected, path.name)
        if not all(entry.isfile() for entry in entries):
            raise SystemExit(f"{path.name}: non-regular source archive member")
        for name in source_files:
            with source.extractfile(prefix + name) as member:
                if member.read() != (ROOT / name).read_bytes():
                    raise SystemExit(f"{path.name}: source bytes differ for {name}")


def main():
    """Check the exact wheel and sdist built for the checkout's project version."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    args = parser.parse_args()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    package = project["name"].replace("-", "_")
    build = f"{package}-{project['version']}"
    wheel = args.dist / f"{build}-py3-none-any.whl"
    source = args.dist / f"{build}.tar.gz"
    # uv build writes a .gitignore for the destination, not a release artifact.
    if {p.name for p in args.dist.iterdir() if p.name != ".gitignore"} != {wheel.name, source.name}:
        raise SystemExit(f"{args.dist}: expected only {wheel.name} and {source.name}")

    sources = runtime_files()
    licenses = set(project["license-files"])
    metadata = {"METADATA", "WHEEL", "entry_points.txt", "RECORD", "top_level.txt"}
    wheel_names = sources | {
        f"{build}.dist-info/{name}" for name in metadata | {f"licenses/{n}" for n in licenses}
    }
    wheel_layout(wheel, wheel_names, sources)

    metadata = {
        "PKG-INFO",
        "SOURCES.txt",
        "dependency_links.txt",
        "entry_points.txt",
        "requires.txt",
        "top_level.txt",
    }
    supported_files = {
        "MANIFEST.in",
        "PKG-INFO",
        "README.md",
        "docs/local-embedding.md",
        "pyproject.toml",
        "requirements-local.txt",
        "requirements.txt",
        "setup.cfg",
        project["readme"],
    }
    prefix = build + "/"
    source_names = (
        sources | licenses | supported_files | {f"{package}.egg-info/{name}" for name in metadata}
    )
    source_layout(source, {prefix + name for name in source_names}, prefix, sources)
    print("Runtime wheel and sdist match the distribution allowlists.")


if __name__ == "__main__":
    main()
