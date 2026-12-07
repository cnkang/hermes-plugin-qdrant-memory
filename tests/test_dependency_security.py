"""Dependency snapshots must retain security fixes across install paths."""

import re
import tomllib
from pathlib import Path


def test_filelock_fix_covers_every_local_dependency_lock():
    """Keep Dependabot #11 fixed in uv and hashed local embedding installs."""
    root = Path(__file__).resolve().parents[1]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    packages = [package for package in lock["package"] if package["name"] == "filelock"]
    cpu = re.search(
        r"^filelock==([0-9.]+)(.*?)(?=^\S|\Z)",
        (root / "requirements-local.txt").read_text(encoding="utf-8"),
        re.M | re.S,
    )
    assert packages
    assert cpu is not None
    assert tuple(map(int, cpu[1].split("."))) >= (4, 3, 0)
    for package in packages:
        assert tuple(map(int, package["version"].split("."))) >= (4, 3, 0)
        assert package["version"] == cpu[1]
        artifacts = [package["sdist"], *package["wheels"]]
        assert set(re.findall(r"--hash=(sha256:[0-9a-f]{64})", cpu[2])) == {
            artifact["hash"] for artifact in artifacts
        }


def test_certifi_trust_store_fix_covers_every_dependency_lock():
    """Keep GHSA-6q48-6c7w-9gw2 fixed in Runtime and hashed CPU installs."""
    root = Path(__file__).resolve().parents[1]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    certifi = next(package for package in lock["package"] if package["name"] == "certifi")
    runtime = re.search(
        r"^certifi==([0-9.]+)$", (root / "requirements.txt").read_text(encoding="utf-8"), re.M
    )
    cpu = re.search(
        r"^certifi==([0-9.]+)(.*?)(?=^\S|\Z)",
        (root / "requirements-local.txt").read_text(encoding="utf-8"),
        re.M | re.S,
    )
    quality = re.search(
        r"^certifi==([0-9.]+)(.*?)(?=^\S|\Z)",
        (root / "requirements-quality.txt").read_text(encoding="utf-8"),
        re.M | re.S,
    )
    assert runtime is not None
    assert cpu is not None
    assert quality is not None
    versions = {
        "uv.lock": certifi["version"],
        "requirements.txt": runtime[1],
        "requirements-local.txt": cpu[1],
        "requirements-quality.txt": quality[1],
    }
    for manifest, version in versions.items():
        assert tuple(map(int, version.split("."))) >= (2026, 10, 19), manifest
    assert len(set(versions.values())) == 1, versions
    artifacts = [certifi["sdist"], *certifi["wheels"]]
    assert set(re.findall(r"--hash=(sha256:[0-9a-f]{64})", quality[2])) == {
        artifact["hash"] for artifact in artifacts
    }
    assert set(re.findall(r"--hash=(sha256:[0-9a-f]{64})", cpu[2])) == {
        artifact["hash"] for artifact in artifacts
    }
