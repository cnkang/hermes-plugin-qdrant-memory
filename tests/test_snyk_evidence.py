"""Exercise both Snyk scan steps without a token or a live service."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
JOB = YAML(typ="safe").load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["snyk"]
STEPS = {step["id"]: step for step in JOB["steps"] if "id" in step}


@pytest.mark.skipif(os.name == "nt", reason="The checked workflow step runs on Ubuntu Bash.")
@pytest.mark.parametrize(
    "scan,file", [("base", "requirements.txt"), ("cpu", "requirements-local.txt")]
)
@pytest.mark.parametrize("status", [0, 1, 2, 3])
def test_scan_keeps_cli_result(tmp_path, scan, file, status):
    """A failed CLI must stay failed even after recording its status."""
    step = STEPS[scan + "_scan"]
    assert "continue-on-error" not in step
    command = step["run"].replace("${{ github.repository }}", "owner/repo")
    output = tmp_path / "output"
    result = subprocess.run(
        [
            "bash",
            "-eo",
            "pipefail",
            "-c",
            'snyk() { printf "%s\\n" "$@"; return "$STATUS"; }\n' + command,
        ],
        env={"GITHUB_OUTPUT": str(output), "RUNNER_TEMP": str(tmp_path), "STATUS": str(status)},
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == status
    assert output.read_text() == f"exit_code={status}\n"
    assert result.stdout.splitlines() == [
        "test",
        f"--file={file}",
        "--package-manager=pip",
        "--command=.scan-env/bin/python",
        "--severity-threshold=high",
        "--remote-repo-url=https://github.com/owner/repo",
        f"--json-file-output={tmp_path}/snyk-{scan}.json",
    ]


def test_cpu_scan_and_evidence_are_not_short_circuited_by_a_finding():
    """Only a completed base scan can lead to the CPU install and scan."""
    assert "continue-on-error" not in JOB
    for key, scan in [("cpu_install", "base_scan"), ("evidence", "cpu_scan")]:
        assert STEPS[key]["if"] == (
            "${{ !cancelled() && (steps." + scan + ".outputs.exit_code == '0' || "
            "steps." + scan + ".outputs.exit_code == '1') }}"
        )
    assert (
        STEPS["cpu_scan"]["if"] == "${{ !cancelled() && steps.cpu_install.outcome == 'success' }}"
    )
    upload = next(
        s for s in JOB["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert upload["if"] == "${{ !cancelled() && steps.evidence.outcome == 'success' }}"
    assert upload["with"]["path"] == "${{ runner.temp }}/snyk-evidence.json"
    assert upload["with"]["if-no-files-found"] == "error"
    assert STEPS["evidence"]["env"] == {
        "BASE_EXIT_CODE": "${{ steps.base_scan.outputs.exit_code }}",
        "CPU_EXIT_CODE": "${{ steps.cpu_scan.outputs.exit_code }}",
    }
    assert "SNYK_TOKEN" not in str(upload)


def _record(tmp_path, data, status="1", *, cpu=None, cpu_status="0"):
    """Run the standalone collector with only synthetic inputs."""
    if data is not None:
        (tmp_path / "snyk-base.json").write_text(json.dumps(data))
    if cpu is None:
        cpu = json.dumps(
            {
                "ok": True,
                "packageManager": "pip",
                "dependencyCount": 7,
                "vulnerabilities": [],
            }
        )
    (tmp_path / "snyk-cpu.json").write_text(cpu)
    return subprocess.run(
        [sys.executable, "-I", "scripts/snyk_evidence.py"],
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "RUNNER_TEMP": str(tmp_path),
            "BASE_EXIT_CODE": status,
            "CPU_EXIT_CODE": cpu_status,
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_SHA": "a" * 40,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_RUN_ID": "42",
            "GITHUB_RUN_ATTEMPT": "3",
            "GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/ci.yml@refs/heads/main",
            "GITHUB_WORKFLOW_SHA": "a" * 40,
            "UNRELATED": "private-fixture",
        },
        capture_output=True,
        timeout=10,
        text=True,
    )


def _report():
    """Model a single advisory reached through two different paths."""
    finding = {"id": "EXAMPLE-1", "packageName": "pkg", "version": "1", "severity": "high"}
    return {
        "ok": False,
        "packageManager": "pip",
        "dependencyCount": 3,
        "org": "private-fixture",
        "vulnerabilities": [
            {**finding, "from": ["private-fixture", "pkg@1"]},
            {**finding, "from": ["private-fixture", "other@2", "pkg@1"]},
        ],
    }


def test_evidence_preserves_every_path_without_exporting_scanner_fields(tmp_path):
    """Keep identical paths and never copy raw names, paths or unrelated data."""
    report = _report()
    report["targetFile"] = "requirements.txt"
    report["vulnerabilities"].append(report["vulnerabilities"][0])
    result = _record(tmp_path, report)
    assert result.returncode == 0, result.stderr
    raw = (tmp_path / "snyk-evidence.json").read_text()
    assert "private-fixture" not in raw
    assert "pkg@1" not in raw
    assert "EXAMPLE-1" not in raw
    doc = json.loads(raw)
    assert doc["run_id"] == "42"
    assert doc["run_attempt"] == "3"
    assert doc["sha"] == "a" * 40
    assert doc["event_name"] == "push"
    assert doc["ref"] == "refs/heads/main"
    assert doc["repository"] == "owner/repo"
    assert doc["workflow_sha"] == doc["sha"]
    base, cpu = doc["scans"]
    assert base["exit_code"] == 1
    assert cpu["exit_code"] == 0
    assert not cpu["paths_sha256"]
    assert base["target_file_reported"] is True
    assert cpu["target_file_reported"] is False
    assert base["display_target_file_reported"] is cpu["display_target_file_reported"] is False
    assert len(base["paths_sha256"]) == 3
    assert len(set(base["paths_sha256"])) == 2
    key = b'["EXAMPLE-1","pkg","1","high",["pkg@1"]]'
    assert base["paths_sha256"].count(hashlib.sha256(key).hexdigest()) == 2
    for scan, file in [(base, "requirements.txt"), (cpu, "requirements-local.txt")]:
        assert scan["manifest"] == file
        assert scan["manifest_sha256"] == hashlib.sha256((ROOT / file).read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "change,status",
    [
        ({}, "0"),
        ({}, "2"),
        ({"ok": True}, "1"),
        ({"ok": 0}, "1"),
        ({"error": "private-fixture"}, "1"),
        ({"targetFile": "requirements-local.txt"}, "1"),
        ({"packageManager": "npm"}, "1"),
        ({"vulnerabilities": []}, "1"),
        ({"vulnerabilities": [{}]}, "1"),
        ({"dependencyCount": 0}, "1"),
        ({"vulnerabilities": None}, "1"),
    ],
)
def test_incomplete_or_inconsistent_scan_cannot_create_evidence(tmp_path, change, status):
    """Incomplete input must not generate an artifact or disclose the report."""
    result = _record(tmp_path, {**_report(), **change}, status)
    assert result.returncode == 1
    assert "Could not validate both Snyk dependency reports." in result.stderr
    assert not (tmp_path / "snyk-evidence.json").exists()
    assert "private-fixture" not in result.stderr + result.stdout


def test_both_snapshots_can_report_findings(tmp_path):
    """A second advisory must remain distinguishable even on the same dependency."""
    report = _report()
    report["vulnerabilities"][0]["id"] = "EXAMPLE-2"
    result = _record(tmp_path, _report(), cpu=json.dumps(report), cpu_status="1")
    assert result.returncode == 0, result.stderr
    base, cpu = json.loads((tmp_path / "snyk-evidence.json").read_text())["scans"]
    assert base["exit_code"] == cpu["exit_code"] == 1
    assert set(base["paths_sha256"]) != set(cpu["paths_sha256"])


@pytest.mark.parametrize(
    "cpu",
    [
        "",
        "[]",
        '{"error":"private-fixture"}',
        '{"ok":false,"ok":true,"vulnerabilities":[],"dependencyCount":1,"packageManager":"pip"}',
    ],
)
def test_bad_cpu_report_cannot_publish_only_the_base_scan(tmp_path, cpu):
    """Both reports must be unambiguous, complete objects."""
    result = _record(tmp_path, _report(), cpu=cpu)
    assert result.returncode == 1
    assert "Could not validate both Snyk dependency reports." in result.stderr
    assert not (tmp_path / "snyk-evidence.json").exists()


@pytest.mark.parametrize("raw", [{}, {"targetFile": ""}, {"targetFile": "requirements.txt"}])
def test_normalized_pip_target_is_checked_separately(tmp_path, raw):
    """The Go CLI can leave targetFile empty even when it displays the right file."""
    base = {**_report(), **raw, "displayTargetFile": "requirements.txt"}
    cpu = {**_report(), "targetFile": "", "displayTargetFile": "requirements-local.txt"}
    result = _record(tmp_path, base, cpu=json.dumps(cpu), cpu_status="1")
    assert result.returncode == 0, result.stderr
    scans = json.loads((tmp_path / "snyk-evidence.json").read_text())["scans"]
    assert [r["target_file_reported"] for r in scans] == [bool(raw.get("targetFile")), False]
    assert all(r["display_target_file_reported"] is True for r in scans)
    assert all(r["exit_code"] == 1 and len(r["paths_sha256"]) == 2 for r in scans)


@pytest.mark.parametrize(
    "fields",
    [
        {"targetFile": ""},
        {"targetFile": "", "displayTargetFile": "requirements-local.txt"},
        {"targetFile": "requirements.txt", "displayTargetFile": "private-fixture"},
        {"targetFile": "requirements-local.txt", "displayTargetFile": "requirements.txt"},
        {"targetFile": None, "displayTargetFile": "requirements.txt"},
        {"targetFile": " ", "displayTargetFile": "requirements.txt"},
        {"displayTargetFile": "../requirements.txt"},
        {"displayTargetFile": None},
    ],
)
def test_conflicting_or_invalid_target_never_exports_evidence(tmp_path, fields):
    """Never guess a target from a basename or accept a conflicting field."""
    result = _record(tmp_path, {**_report(), **fields})
    assert result.returncode == 1
    assert "base: target" in result.stderr
    assert "private-fixture" not in result.stderr
    assert not (tmp_path / "snyk-evidence.json").exists()


def test_report_errors_identify_stage_without_echoing_values(tmp_path):
    """Differentiate a CLI file problem from a report rejected by the parser."""
    missing = _record(tmp_path, None)
    assert missing.returncode == 1
    assert "base: report file" in missing.stderr
    assert str(tmp_path) not in missing.stderr
    result = _record(tmp_path, _report(), cpu="private-fixture")
    assert result.returncode == 1
    assert "cpu: JSON" in result.stderr
    assert "private-fixture" not in result.stderr
    assert not (tmp_path / "snyk-evidence.json").exists()


@pytest.mark.parametrize("extra", [None, {"id": "PRIVATE-ADVISORY"}, {"version": "0.28.1"}])
def test_receipt_denotes_only_the_exact_one_time_tuple(tmp_path, extra):
    """Bind the diagnostic to the sole approved identity without exposing raw findings."""
    target = {
        "id": "SNYK-PYTHON-HTTPX-23352778",
        "packageName": "httpx",
        "version": "0.29.0",
        "severity": "high",
        "from": ["private-fixture", "httpx@0.29.0"],
    }
    report = _report()
    report["targetFile"] = "requirements.txt"
    report["vulnerabilities"] = [target]
    if extra is not None:
        other = {**target, **extra}
        other["from"] = ["private-fixture", f"httpx@{other['version']}"]
        report["vulnerabilities"].append(other)
    result = _record(tmp_path, report)
    assert result.returncode == 0, result.stderr
    raw = (tmp_path / "snyk-evidence.json").read_text()
    receipt = json.loads(raw)
    assert receipt["schema"] == 2
    assert receipt["scans"][0]["only_httpx_081_finding"] is (extra is None)
    assert receipt["scans"][1]["only_httpx_081_finding"] is False
    assert not any(value in raw for value in ("PRIVATE-ADVISORY", "private-fixture", "httpx@"))
