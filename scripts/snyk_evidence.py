"""Record two completed Snyk Open Source scans without exporting the raw reports."""

import hashlib
import json
import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def unique_object(items):
    """Reject ambiguous report fields instead of keeping the last value."""
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def path_digest(finding):
    """Hash the advisory and full dependency chain except the private project root."""
    chain = finding["from"]
    identity = [finding[field] for field in ("id", "packageName", "version", "severity")]
    if not isinstance(chain, list) or len(chain) < 2:
        raise ValueError
    if not all(isinstance(item, str) and item for item in identity + chain):
        raise ValueError
    if chain[-1] != f"{finding['packageName']}@{finding['version']}":
        raise ValueError
    canonical = json.dumps([*identity, chain[1:]], separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def scan(temp, name, manifest):
    """Reject failed, incomplete or inconsistent single-project pip reports."""
    code = os.environ[f"{name.upper()}_EXIT_CODE"]
    report = json.loads((temp / f"snyk-{name}.json").read_bytes(), object_pairs_hook=unique_object)
    if not isinstance(report, dict) or "error" in report or report["packageManager"] != "pip":
        raise ValueError
    paths = report["vulnerabilities"]
    if (
        not isinstance(paths, list)
        or code != ("1" if paths else "0")
        or report["ok"] is not (code == "0")
    ):
        raise ValueError
    count = report["dependencyCount"]
    if type(count) is not int or count < 1:
        raise ValueError
    reported = "targetFile" in report
    if reported and report["targetFile"] not in (manifest, f"./{manifest}", str(ROOT / manifest)):
        raise ValueError
    return {
        "manifest": manifest,
        "target_file_reported": reported,
        "manifest_sha256": hashlib.sha256((ROOT / manifest).read_bytes()).hexdigest(),
        "exit_code": int(code),
        "dependency_count": count,
        "paths_sha256": sorted(path_digest(finding) for finding in paths),
    }


def main():
    """Bind the two reports to their GitHub run, attempt, workflow and checkout."""
    temp = Path(os.environ["RUNNER_TEMP"])
    context = (
        "repository",
        "event_name",
        "ref",
        "sha",
        "workflow_ref",
        "workflow_sha",
        "run_id",
        "run_attempt",
    )
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    result = {
        "schema": 1,
        **{key: os.environ[f"GITHUB_{key.upper()}"] for key in context},
        "version": project["version"],
        "scans": [
            scan(temp, "base", "requirements.txt"),
            scan(temp, "cpu", "requirements-local.txt"),
        ],
    }
    (temp / "snyk-evidence.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, OSError, ValueError):
        raise SystemExit("Could not validate both Snyk dependency reports.") from None
