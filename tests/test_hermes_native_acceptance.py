"""Verify native Hermes version resolution, upgrade selection and workflow boundaries."""

import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    """Load a repository script without requiring the Hermes host."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


versions = load("hermes_native_versions")
acceptance = load("hermes_native_acceptance")


def workflow(name):
    """Read a workflow and normalize its trigger key."""
    data = YAML(typ="safe").load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))
    if True in data:
        data["on"] = data.pop(True)
    return data


def release(tag, commit, identifier, *, canary=False):
    """Build a published release fixture."""
    return {
        "id": identifier,
        "tag_name": tag,
        "draft": False,
        "prerelease": canary,
        "immutable": True,
        "published_at": "2026-12-27T00:00:00Z",
        "html_url": f"https://github.com/{versions.UPSTREAM}/releases/tag/{tag}",
        "target_commitish": "main" if canary else commit,
    }


@pytest.fixture
def snapshot():
    """Build metadata for a newer stable release, main, canary and Catalog."""
    stable = "a" * 40
    main = "b" * 40
    canary = "c" * 40
    tag_object = "d" * 40
    canary_tag = "canary.20261227T064431Z-v1.2.0"
    older_canary = "canary.20261226T064431Z-v1.2.0"
    data = {
        "releases/latest": release("v1.2.0", stable, 2),
        "git/ref/heads/main": {"ref": "refs/heads/main", "object": {"sha": main, "type": "commit"}},
        "git/ref/tags/v1.2.0": {
            "ref": "refs/tags/v1.2.0",
            "object": {"sha": tag_object, "type": "tag"},
        },
        f"git/tags/{tag_object}": {
            "sha": tag_object,
            "tag": "v1.2.0",
            "object": {"sha": stable, "type": "commit"},
            "message": json.dumps({"commit": stable, "version": "1.2.0", "releaseId": 2}),
        },
        f"compare/{versions.MINIMUM}...{stable}?per_page=1": {
            "status": "ahead",
            "merge_base_commit": {"sha": versions.MINIMUM},
        },
        f"compare/{stable}...{main}?per_page=1": {
            "status": "ahead",
            "merge_base_commit": {"sha": stable},
        },
        "releases?per_page=100": [
            release(older_canary, "e" * 40, 3, canary=True),
            release(canary_tag, canary, 4, canary=True),
            release("v1.3.0-rc.1", "f" * 40, 5, canary=False),
        ],
        f"git/ref/tags/{canary_tag}": {
            "ref": f"refs/tags/{canary_tag}",
            "object": {"sha": canary, "type": "commit"},
        },
    }
    result = {versions.PREFIX + key: value for key, value in data.items()}
    result["catalog"] = {
        "entries": [
            {
                "name": "qdrant-memory",
                "repo": versions.PLUGIN_REPO,
                "sha": "1" * 40,
                "version": "0.8.1",
            }
        ],
        "removed": [],
    }
    return result


def api(snapshot, endpoint):
    """Return one mutable API fixture entry."""
    return snapshot[versions.PREFIX + endpoint]


def test_stable_floor_is_at_least_hermes_1_1_2():
    """The reviewed latest-stable floor cannot fall behind Hermes 1.1.2."""
    assert versions.STABLE_FLOOR_VERSION == "v1.1.2"
    assert versions.STABLE_FLOOR == "d8778557d325ba4ad5c7da02ec9717c7e7b72e66"
    assert versions.version(versions.STABLE_FLOOR_VERSION) >= (1, 1, 2)


def test_resolves_new_stable_release_and_optional_canary(snapshot):
    """A newer verified stable release advances automatically to an exact commit."""
    result = versions.resolve(versions.Metadata(snapshot), canary=True)
    assert result["hosts"]["minimum"]["sha"] == versions.MINIMUM
    assert result["hosts"]["latest-stable"]["version"] == "v1.2.0"
    assert result["hosts"]["latest-stable"]["sha"] == "a" * 40
    assert result["hosts"]["latest-stable"]["release_id"] == 2
    assert result["hosts"]["latest-main"]["sha"] == "b" * 40
    assert result["hosts"]["canary"]["sha"] == "c" * 40
    assert result["catalog"]["sha"] == "1" * 40
    assert "canary" not in versions.resolve(versions.Metadata(snapshot))["hosts"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("draft", True),
        ("prerelease", True),
        ("immutable", False),
        ("published_at", None),
        ("tag_name", "v1.2.0-rc.1"),
        ("tag_name", "v1.1.0"),
        ("tag_name", "v1.1.1"),
        ("tag_name", "v1.1.2"),
        ("target_commitish", "9" * 40),
        ("html_url", "https://github.com/example/hermes-agent/releases/tag/v1.2.0"),
    ],
)
def test_rejects_untrusted_stable_releases(snapshot, field, value):
    """Drafts, prereleases, mutable releases, foreign releases and rollbacks fail closed."""
    api(snapshot, "releases/latest")[field] = value
    metadata = versions.Metadata(snapshot)
    with pytest.raises(versions.ResolutionError):
        versions.resolve(metadata)


@pytest.mark.parametrize("change", ["tag", "message", "ancestry", "missing"])
def test_rejects_inconsistent_or_missing_commit_evidence(snapshot, change):
    """Tag and ancestry mismatches never fall back to an older Hermes revision."""
    annotated = api(snapshot, "git/tags/" + "d" * 40)
    if change == "tag":
        annotated["tag"] = "v1.2.1"
    elif change == "message":
        annotated["message"] = json.dumps({"commit": "9" * 40})
    elif change == "ancestry":
        key = f"compare/{versions.MINIMUM}...{'a' * 40}?per_page=1"
        api(snapshot, key)["status"] = "diverged"
    else:
        del snapshot[versions.PREFIX + "releases/latest"]
    metadata = versions.Metadata(snapshot)
    with pytest.raises(versions.ResolutionError):
        versions.resolve(metadata)


def test_canary_failure_does_not_remove_primary_hosts(snapshot):
    """An unavailable optional canary is recorded while primary inputs remain usable."""
    snapshot[versions.PREFIX + "releases?per_page=100"] = None
    result = versions.resolve(versions.Metadata(snapshot), canary=True)
    assert set(result["hosts"]) == {"minimum", "latest-stable", "latest-main"}
    assert "canary" in result["errors"]


@pytest.mark.parametrize("change", ["foreign", "duplicate", "removed", "short", "missing"])
def test_rejects_invalid_catalog_entries(snapshot, change):
    """Only one valid published entry for this plugin can start the Catalog upgrade."""
    catalog = snapshot["catalog"]
    if change == "foreign":
        catalog["entries"][0]["repo"] = "https://github.com/example/plugin"
    elif change == "duplicate":
        catalog["entries"].append(copy.deepcopy(catalog["entries"][0]))
    elif change == "removed":
        catalog["removed"] = [{"name": "qdrant-memory"}]
    elif change == "short":
        catalog["entries"][0]["sha"] = "1234567"
    else:
        catalog["entries"] = []
    with pytest.raises(versions.ResolutionError):
        versions.catalog_entry(catalog)


def test_upgrade_paths_verify_catalog_manifest_and_ancestry(monkeypatch):
    """The current Catalog and both retained releases produce independent upgrade cases."""
    calls = []

    def fake_git(repo, env, *args):
        """Return a synthetic manifest and record ancestry checks."""
        calls.append(args)
        if args[0] == "show":
            return "name: qdrant-memory\nversion: 0.8.1"
        return ""

    monkeypatch.setattr(acceptance, "git", fake_git)
    candidate = "3" * 40
    catalog = {"sha": "1" * 40, "version": "0.8.1"}
    paths = acceptance.upgrade_paths(ROOT, {}, candidate, catalog)
    assert paths == {
        "upgrade-catalog": "1" * 40,
        "upgrade-0.8.0": acceptance.PREVIOUS,
        "upgrade": acceptance.PUBLISHED,
    }
    assert sum(call[0] == "merge-base" for call in calls) == 3

    with pytest.raises(RuntimeError, match="Catalog version"):
        acceptance.upgrade_paths(ROOT, {}, candidate, {**catalog, "version": "0.8.2"})


def test_upgrade_paths_deduplicate_identical_catalog_revision(monkeypatch):
    """An identical retained revision is exercised once by the Catalog case."""

    def fake_git(repo, env, *args):
        """Return the retained release manifest."""
        return "version: 0.7.3" if args[0] == "show" else ""

    monkeypatch.setattr(acceptance, "git", fake_git)
    paths = acceptance.upgrade_paths(
        ROOT, {}, "3" * 40, {"sha": acceptance.PUBLISHED, "version": "0.7.3"}
    )
    assert paths == {
        "upgrade-catalog": acceptance.PUBLISHED,
        "upgrade-0.8.0": acceptance.PREVIOUS,
    }


def test_upgrade_paths_reject_nonancestor_catalog(tmp_path):
    """A Catalog commit outside the candidate history fails the real Git ancestry check."""

    def git(*args):
        """Run Git in the disposable test repository."""
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Synthetic Test")
    git("config", "user.email", "synthetic@example.invalid")
    (tmp_path / "plugin.yaml").write_text("version: 0.8.1\n", encoding="utf-8")
    git("add", "plugin.yaml")
    git("commit", "-qm", "first")
    first = git("rev-parse", "HEAD")
    (tmp_path / "plugin.yaml").write_text("version: 0.8.2\n", encoding="utf-8")
    git("commit", "-qam", "second")
    second = git("rev-parse", "HEAD")
    with pytest.raises(RuntimeError):
        acceptance.upgrade_paths(
            tmp_path,
            {"PATH": "/usr/bin:/bin"},
            first,
            {"sha": second, "version": "0.8.2"},
        )


def matches(path, pattern):
    """Match the simple path patterns used by the native workflow."""
    expression = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(expression, path) is not None


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_native_workflow_triggers_for_runtime_and_installation_changes(event):
    """Relevant Runtime, packaging, dependency and acceptance changes start native checks."""
    patterns = workflow("hermes-native-acceptance.yml")["on"][event]["paths"]
    relevant = [
        "qdrant_memory/provider.py",
        "qdrant_memory/runtime.py",
        "qdrant_memory/extraction.py",
        "qdrant_memory/shared_recall.py",
        "qdrant_memory/config.py",
        "qdrant_memory/credential_detector.py",
        "qdrant_memory/private_paths.py",
        "qdrant_memory/new_module.py",
        "__init__.py",
        "plugin.yaml",
        "pyproject.toml",
        "MANIFEST.in",
        "uv.lock",
        "requirements.txt",
        "requirements-local.txt",
        "scripts/hermes_native_acceptance.py",
        "scripts/hermes_native_versions.py",
        ".github/workflows/hermes-native-acceptance.yml",
    ]
    for path in relevant:
        assert any(matches(path, pattern) for pattern in patterns), path
    assert not any(matches("docs/vision.md", pattern) for pattern in patterns)


def test_native_workflow_keeps_primary_gates_and_credentials_separate():
    """Minimum and stable hosts block, while upstream preview lanes only warn."""
    data = workflow("hermes-native-acceptance.yml")
    assert data["permissions"] == {"contents": "read"}
    native = data["jobs"]["native"]
    assert (
        native["continue-on-error"]
        == "${{ matrix.host == 'latest-main' || matrix.host == 'canary' }}"
    )
    assert data["on"]["workflow_dispatch"]["inputs"]["include_canary"]["default"] is False
    text = (ROOT / ".github/workflows/hermes-native-acceptance.yml").read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "pull_request_target" not in text
    assert "does not auto-file issues" in text
    assert "a maintainer repairs compatibility" in text
    steps = native["steps"]
    run = next(step for step in steps if step.get("name", "").startswith("Run real Hermes"))
    assert "GH_TOKEN" not in run["env"]
    assert "--cap-drop=ALL" in run["run"]
    assert "--inputs /inputs.json" in run["run"]
    for job in data["jobs"].values():
        assert job["runs-on"] == "ubuntu-24.04"
        assert "environment" not in job
        if any("git bundle create" in step.get("run", "") for step in job["steps"]):
            checkout = next(
                step
                for step in job["steps"]
                if step.get("uses", "").startswith("actions/checkout@")
            )
            # Shallow checkouts produce bundles that reference missing parent commits.
            assert checkout["with"].get("fetch-depth") == 0


def test_required_ci_uses_minimum_and_latest_stable_as_primary_hosts():
    """The required behavior and dependency checks retain both supported release gates."""
    jobs = workflow("ci.yml")["jobs"]
    for name in ("tests", "host-pins"):
        job = jobs[name]
        assert [host["name"] for host in job["strategy"]["matrix"]["host"]] == [
            "minimum",
            "latest-stable",
            "latest-main",
        ]
        assert job["needs"] == "hermes-versions"
        assert job["continue-on-error"] == "${{ matrix.host.name == 'latest-main' }}"
        warning = next(
            step for step in job["steps"] if step.get("name") == "Surface latest-main early warning"
        )
        assert warning["if"] == "${{ always() && matrix.host.name == 'latest-main' }}"
        assert "::warning::" in warning["run"]
        assert "GITHUB_STEP_SUMMARY" in warning["run"]
        assert "does not auto-file issues" in warning["run"]
        blocking = [
            host["name"]
            for host in job["strategy"]["matrix"]["host"]
            if host["name"] != "latest-main"
        ]
        assert blocking == ["minimum", "latest-stable"]
    assert "hermes-versions" in jobs["scan-gate"]["needs"]


def test_real_models_run_only_on_manual_or_scheduled_events():
    """Pull requests retain synthetic checks and do not start real-model workflows."""
    smoke = workflow("owner-model-smoke.yml")
    assert set(smoke["on"]) == {"workflow_dispatch", "schedule"}
    local = workflow("local-embedding.yml")
    assert "schedule" in local["on"]
    real_steps = 0
    for name in ("cpu-model", "cpu-model-macos"):
        for step in local["jobs"][name]["steps"]:
            if step.get("name") in {
                "Prepare pinned artifacts without an Ollama service",
                "Require real offline CPU model and official MCP acceptance",
                "Reject skipped or incomplete real-model acceptance",
            }:
                real_steps += 1
                assert step["if"] == (
                    "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
                )
    assert real_steps == 6
    cloud = workflow("cloud-smoke.yml")
    assert "pull_request" not in cloud["on"]
    for job in cloud["jobs"].values():
        assert job["environment"] == "qdrant-cloud"
        assert "github.ref == 'refs/heads/main'" in job["if"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux native acceptance")
def test_timed_out_command_stops_descendant_processes(tmp_path):
    """A timed-out installer cannot leave a child process running in the test profile."""
    pid_file = tmp_path / "child.pid"
    code = (
        "import pathlib, subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        "start_new_session=True); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); "
        "time.sleep(60)"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        acceptance.run([sys.executable, "-c", code], dict(os.environ), timeout=2)
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            state = Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            # The child can exit between opening and reading its procfs entry.
            break
        if state == "Z":
            break
        time.sleep(0.02)
    else:
        os.kill(child, 9)
        pytest.fail("descendant process survived the timeout")
