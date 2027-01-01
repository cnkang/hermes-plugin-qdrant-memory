"""Exercise the one-time release policy with synthetic receipts and ephemeral keys."""

from __future__ import annotations

import importlib
import io
import shutil
import subprocess
import urllib.error
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
CI = 11
CLOUD = 12
ART = 13
NAME = f"runtime-snyk-evidence-{CI}-1"


@pytest.fixture
def actual_policy(monkeypatch):
    """Import as the workflow does and isolate the test date."""
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("check_runtime_090_exception")
    monkeypatch.setattr(module, "EXPIRES", "2099-01-01T00:00:00Z")
    return module


@pytest.fixture
def policy(actual_policy, monkeypatch):
    """Supply committed inputs for API unit tests using a synthetic SHA."""
    monkeypatch.setattr(
        actual_policy, "_committed", lambda _sha, name: (actual_policy.ROOT / name).read_bytes()
    )
    return actual_policy


def _step(name, result="success"):
    return dict(name=name, status="completed", conclusion=result)


def _archive(files):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as zipped:
        for name, data in files.items():
            zipped.writestr(name, data)
    return raw.getvalue()


def _tag_rules(policy):
    return {
        "id": 24971126,
        "source": policy.REPO,
        "source_type": "Repository",
        "target": "tag",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
        "rules": [{"type": "update"}, {"type": "deletion"}],
        "updated_at": "2026-10-13T12:12:43.246+08:00",
        "bypass_actors": [],
    }


def _pypi_review(policy, run):
    reviewer = {"id": policy.MAINTAINER_ID, "login": "cnkang", "type": "User"}
    environment = {
        "id": policy.PYPI_ENVIRONMENT_ID,
        "name": "pypi",
        "protection_rules": [
            {"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": reviewer}]}
        ],
    }
    approved = {
        "state": "approved",
        "user": reviewer,
        "environments": [{"id": environment["id"], "name": "pypi"}],
    }
    return {"environments/pypi": environment, f"actions/runs/{run}/approvals": [approved]}


class _Fixture:
    """Exact synthetic GitHub data for the successful exception path."""

    def __init__(self, policy, sha=SHA):
        self.p = policy
        self.sha = sha
        self.rules = _tag_rules(policy)
        self.reports = [
            {
                "manifest": name,
                "manifest_sha256": policy._digest(policy._committed(sha, name)),
                "target_file_reported": False,
                "display_target_file_reported": True,
                "exit_code": 1,
                "dependency_count": 1,
                "only_httpx_090_finding": True,
                "paths_sha256": [str(n) * 64],
            }
            for n, name in enumerate(policy.MANIFESTS, start=1)
        ]
        self.receipt = dict(
            schema=3,
            repository=policy.REPO,
            event_name="push",
            ref="refs/heads/main",
            sha=self.sha,
            workflow_ref=f"{policy.REPO}/{policy.CI[1]}@refs/heads/main",
            workflow_sha=self.sha,
            run_id=str(CI),
            run_attempt="1",
            version=policy.VERSION,
            scans=self.reports,
        )
        self.ci = self._run(CI, policy.CI, "failure")
        self.cloud = self._run(CLOUD, policy.CLOUD, "success")
        self.ci_jobs = {name: _step(name) for name in policy.PASSED_CI_JOBS}
        self.ci_jobs["Snyk code security"]["steps"] = [
            _step("Require Snyk credentials"),
            _step("Scan source"),
        ]
        self.ci_jobs[policy.SECURITY_GATE] = {
            **_step(policy.SECURITY_GATE, "failure"),
            "steps": [_step("Require successful tests and authenticated scans", "failure")],
        }
        self.ci_jobs[policy.SNYK] = {
            **_step(policy.SNYK, "failure"),
            "steps": [
                *[_step(n, "failure") for n in sorted(policy.FAILED_SCAN_STEPS)],
                *[_step(n, "skipped") for n in sorted(policy.SKIPPED_MONITORS)],
                _step("Require Snyk credentials"),
                _step("Install and verify optional CPU security snapshot"),
                _step("Record both completed dependency scans"),
                _step("Upload dependency evidence only"),
                _step("Check out Hermes dependency manager"),
                _step("Post Check out Hermes dependency manager", "skipped"),
            ],
        }
        for name in ("Dependency review", "Optional lint compatibility probe"):
            self.ci_jobs[name] = _step(name, "skipped")
        name = "Authenticated Cloud integration"
        self.cloud_jobs = {
            name: {
                **_step(name),
                "steps": [
                    _step("Prepare scoped Cloud parameters"),
                    _step("Build isolated dependencies through PM"),
                    _step("Exercise authenticated Cloud"),
                    _step("Remove scoped credentials"),
                ],
            },
        }
        self.archive = _archive({"snyk-evidence.json": policy.canonical(self.receipt)})
        self.artifact = dict(
            id=ART,
            name=NAME,
            expired=False,
            size_in_bytes=len(self.archive),
            digest=f"sha256:{policy._digest(self.archive)}",
            workflow_run=dict(
                id=CI,
                head_sha=self.sha,
                head_branch="main",
                repository_id=policy.REPO_ID,
                head_repository_id=policy.REPO_ID,
            ),
        )

    def _run(self, run, workflow, conclusion):
        p = self.p
        return dict(
            id=run,
            workflow_id=workflow[0],
            path=workflow[1],
            repository={"id": p.REPO_ID},
            head_repository={"id": p.REPO_ID, "full_name": p.REPO},
            head_sha=self.sha,
            event="push",
            head_branch="main",
            status="completed",
            conclusion=conclusion,
            run_attempt=1,
        )

    def update_archive(self, extra=None):
        """Refresh synthetic provider metadata alongside changed scan contents."""
        self.archive = _archive(
            {"snyk-evidence.json": self.p.canonical(self.receipt), **(extra or {})}
        )
        self.artifact.update(
            digest=f"sha256:{self.p._digest(self.archive)}", size_in_bytes=len(self.archive)
        )

    def api(self, endpoint):
        """Return only the structurally expected read-only API responses."""
        ci_id, cloud_id = self.p.CI[0], self.p.CLOUD[0]
        query = f"head_sha={self.sha}&branch=main&event=push"
        values = {
            "rulesets/24971126": self.rules,
            f"actions/workflows/{ci_id}/runs?{query}": {
                "total_count": 1,
                "workflow_runs": [self.ci],
            },
            f"actions/workflows/{cloud_id}/runs?{query}": {
                "total_count": 1,
                "workflow_runs": [self.cloud],
            },
            f"actions/runs/{CI}": self.ci,
            f"actions/runs/{CLOUD}": self.cloud,
            f"actions/runs/{CI}/attempts/{self.ci['run_attempt']}/jobs?per_page=100": {
                "total_count": len(self.ci_jobs),
                "jobs": list(self.ci_jobs.values()),
            },
            f"actions/runs/{CLOUD}/attempts/1/jobs?per_page=100": {
                "total_count": len(self.cloud_jobs),
                "jobs": list(self.cloud_jobs.values()),
            },
            f"actions/runs/{CI}/artifacts?per_page=100": {
                "total_count": 1,
                "artifacts": [self.artifact],
            },
            f"actions/artifacts/{ART}": self.artifact,
        }
        return values[endpoint]

    def download(self, artifact_id):
        """Verify the consumer requested the authorized receipt."""
        assert artifact_id == ART
        return self.archive

    def payload(self):
        """Return the complete proposal for the currently visible evidence."""
        return self.p.observed_payload(self.api, self.download, self.sha, CI, CLOUD)


def _fixture_signature(payload, signature):
    """Keep metadata tests independent from the cryptographic implementation."""
    assert payload["sha"] == SHA
    assert signature == "fixture signature"


def _accept(p, fixture, approval):
    raw = p.canonical({"approval": approval, "signature": "fixture signature"})
    p._accept(raw, SHA, fixture.api, fixture.download, _fixture_signature)


def test_exact_approval_with_two_genuine_scans(policy):
    """Only the approved, complete failed workflow can satisfy this one-time rule."""
    e = _Fixture(policy)
    approval = e.payload()
    assert approval["finding"] == policy.HTTPX_090_FINDING
    assert approval["version"] == "0.9.0"
    assert policy.NAMESPACE == "qdrant-memory-runtime-090-risk"
    _accept(policy, e, approval)


@pytest.mark.parametrize(
    "mutation",
    [
        "repo",
        "head",
        "workflow",
        "dispatch",
        "attempt",
        "sonar",
        "credentials",
        "monitor",
        "cloud",
        "schema",
        "manifest",
        "target",
        "scope",
        "more_findings",
        "new_path",
        "exit_code",
        "expired_archive",
        "wrong_archive_run",
        "archive_bytes",
        "extra_archive_file",
        "tag_rules_changed",
    ],
)
def test_evidence_changes_fail_closed(policy, mutation):
    """Reject any evidence change or alternate failure instead of accepting the old signature."""
    e = _Fixture(policy)
    approval = e.payload()
    if mutation in {"repo", "head", "workflow", "dispatch", "attempt"}:
        key, value = {
            "repo": ("head_repository", {"id": 7, "full_name": "other/repo"}),
            "head": ("head_sha", "b" * 40),
            "workflow": ("path", ".github/workflows/other.yml"),
            "dispatch": ("event", "workflow_dispatch"),
            "attempt": ("run_attempt", 2),
        }[mutation]
        e.ci[key] = value
    elif mutation in {
        "schema",
        "scope",
        "manifest",
        "target",
        "more_findings",
        "new_path",
        "exit_code",
    }:
        if mutation == "schema":
            e.receipt["schema"] = 1
        elif mutation == "scope":
            e.reports.pop()
        else:
            key, value = {
                "manifest": ("manifest_sha256", "f" * 64),
                "target": ("display_target_file_reported", False),
                "more_findings": ("only_httpx_090_finding", False),
                "new_path": ("paths_sha256", ["f" * 64]),
                "exit_code": ("exit_code", 2),
            }[mutation]
            e.reports[0][key] = value
        e.update_archive()
    elif mutation == "sonar":
        e.ci_jobs["SonarCloud quality gate"]["conclusion"] = "failure"
    elif mutation in {"credentials", "monitor"}:
        name = (
            "Require Snyk credentials"
            if mutation == "credentials"
            else "Monitor main dependency snapshot"
        )
        next(s for s in e.ci_jobs[policy.SNYK]["steps"] if s["name"] == name)["conclusion"] = (
            "failure"
        )
    elif mutation == "cloud":
        e.cloud_jobs["Authenticated Cloud integration"]["steps"][2]["conclusion"] = "skipped"
    elif mutation == "expired_archive":
        e.artifact["expired"] = True
    elif mutation == "wrong_archive_run":
        e.artifact["workflow_run"]["id"] = 3
    elif mutation == "archive_bytes":
        e.archive = b"not matching the digest"
    elif mutation == "extra_archive_file":
        e.update_archive({"unrelated.txt": b"extra"})
    elif mutation == "tag_rules_changed":
        e.rules["updated_at"] = "2026-10-14T00:00:00Z"
    with pytest.raises(policy.Denied):
        _accept(policy, e, approval)


@pytest.mark.parametrize(
    "field,value",
    [
        ("repository", "owner/other"),
        ("version", "0.8.0"),
        ("version", "0.8.1"),
        ("version", "0.8.2"),
        ("finding", {"id": "OTHER"}),
        ("expires_at", "2099-01-02T00:00:00Z"),
    ],
)
def test_signature_cannot_widen_policy(policy, field, value):
    """A valid signature cannot extend the fixed release scope or expiry."""
    e = _Fixture(policy)
    approval = e.payload()
    approval[field] = value
    with pytest.raises(policy.Denied, match="scope"):
        _accept(policy, e, approval)


def test_expiry_is_exclusive_and_other_workflows_must_pass(policy):
    """Neither an expired approval nor an unrelated gate failure can begin publication."""
    with pytest.raises(policy.Denied, match="expired"):
        policy._unexpired(datetime.fromisoformat(policy.EXPIRES))
    config = {"workflows": {"CI": {"status": "failed"}, "CodeQL": {"status": "incomplete"}}}
    with pytest.raises(policy.Denied, match="workflow"):
        policy._require_ordinary_checks(config)


def _tag_env(p):
    return {
        "GITHUB_REPOSITORY": p.REPO,
        "GITHUB_REPOSITORY_ID": str(p.REPO_ID),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": f"refs/tags/{p.TAG}",
        "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": f"{p.REPO}/.github/workflows/publish.yml@refs/tags/{p.TAG}",
        "GITHUB_SHA": SHA,
        "GITHUB_RUN_ATTEMPT": "1",
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("GITHUB_EVENT_NAME", "workflow_dispatch"),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_REF", "refs/heads/main"),
        ("GITHUB_REF_PROTECTED", "false"),
        ("GITHUB_SHA", "b" * 40),
        ("GITHUB_REPOSITORY_ID", "7"),
    ],
)
def test_only_the_first_protected_push_can_apply(policy, key, value):
    """Illegal workflow contexts are rejected before any API or signature work."""
    env = _tag_env(policy)
    env[key] = value
    with pytest.raises(policy.Denied, match="first formal"):
        policy._tag_approval(SHA, api=lambda _: pytest.fail("unexpected external read"), env=env)


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="OpenSSH required")
def test_real_detached_signature_binds_exact_bytes(policy, tmp_path):
    """Use ephemeral test keys; no actual maintainer key or tag is used."""
    key = tmp_path / "fixture_signer"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    public = key.with_suffix(".pub").read_text().split()
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f"cnkang {public[0]} {public[1]}\n")
    doc = tmp_path / "approval.json"
    original = _Fixture(policy).payload()
    doc.write_bytes(policy.canonical(original))
    subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-n", policy.NAMESPACE, "-f", str(key), str(doc)],
        check=True,
        capture_output=True,
    )
    sig = doc.with_suffix(".json.sig").read_text()
    policy._verify_signature(original, sig, allowed)
    with pytest.raises(subprocess.CalledProcessError):
        policy._verify_signature({**original, "sha": "c" * 40}, sig, allowed)

    legacy = tmp_path / "legacy.json"
    legacy.write_bytes(doc.read_bytes())
    subprocess.run(
        [
            "ssh-keygen",
            "-Y",
            "sign",
            "-n",
            "qdrant-memory-runtime-081-risk",
            "-f",
            str(key),
            str(legacy),
        ],
        check=True,
        capture_output=True,
    )
    with pytest.raises(subprocess.CalledProcessError):
        policy._verify_signature(original, legacy.with_suffix(".json.sig").read_text(), allowed)


@pytest.mark.parametrize(
    "name",
    [
        "Resolve Hermes compatibility revisions",
        "Host pin compatibility (latest-stable, Python 3.11)",
        "Behavior contracts (latest-stable, Python 3.11)",
    ],
)
def test_hermes_checks_cannot_be_missing_or_skipped(policy, name):
    """A dependency decision never authorizes missing Hermes coverage."""
    jobs = _Fixture(policy).ci_jobs
    jobs[name]["conclusion"] = "skipped"
    with pytest.raises(policy.Denied, match="CI job"):
        policy._require_ci(jobs)
    del jobs[name]
    with pytest.raises(policy.Denied, match="CI job"):
        policy._require_ci(jobs)


def test_previous_receipt_schema_is_rejected(policy):
    """Even a relabelled legacy scan must fail before signature preparation."""
    fixture = _Fixture(policy)
    fixture.receipt["schema"] = 2
    with pytest.raises(policy.Denied):
        policy._receipt_paths(policy.canonical(fixture.receipt), SHA, CI, 1)


def test_tag_annotation_never_authorizes_a_different_commit(policy):
    """A genuine protected tag can carry data only for its own exact commit."""
    tag_id = "d" * 40
    replies = {
        "rulesets/24971126": {
            "enforcement": "active",
            "target": "tag",
            "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
            "rules": [{"type": "update"}, {"type": "deletion"}],
            "bypass_actors": [],
        },
        f"git/ref/tags/{policy.TAG}": {"object": {"type": "tag", "sha": tag_id}},
        f"git/tags/{tag_id}": {
            "tag": policy.TAG,
            "sha": tag_id,
            "message": "signed-record fixture",
            "object": {"type": "commit", "sha": SHA},
        },
    }
    assert policy._tag_approval(SHA, replies.__getitem__, _tag_env(policy)) == (
        tag_id,
        b"signed-record fixture",
    )
    replies[f"git/tags/{tag_id}"]["object"]["sha"] = "b" * 40
    env = _tag_env(policy)
    with pytest.raises(policy.Denied, match="target"):
        policy._tag_approval(SHA, replies.__getitem__, env)


@pytest.mark.parametrize("mutation", [None, "bytes", "extra", "wrong_run", "wrong_digest"])
def test_upload_rechecks_the_same_build_bytes(policy, tmp_path, monkeypatch, mutation):
    """A clean environment approval is not proof of artifact identity."""
    names = (
        "hermes_plugin_qdrant_memory-0.9.0-py3-none-any.whl",
        "hermes_plugin_qdrant_memory-0.9.0.tar.gz",
    )
    files = dict(zip(names, (b"candidate-wheel fixture", b"candidate-source fixture"), strict=True))
    archive = _archive(files)
    run = 50
    info = {
        "id": ART,
        "name": "runtime-distributions",
        "expired": False,
        "size_in_bytes": len(archive),
        "digest": "sha256:" + policy._digest(archive),
        "workflow_run": {
            "id": run,
            "head_sha": SHA,
            "repository_id": policy.REPO_ID,
            "head_repository_id": policy.REPO_ID,
        },
    }
    (tmp_path / "dist").mkdir()
    for name, content in files.items():
        (tmp_path / "dist" / name).write_bytes(content)
    monkeypatch.setattr(policy, "ROOT", tmp_path)
    replies = {
        f"actions/runs/{run}/artifacts?per_page=100": {"total_count": 1, "artifacts": [info]},
        f"actions/artifacts/{ART}": info,
        **_pypi_review(policy, run),
    }
    monkeypatch.setattr(policy, "gh_api", replies.__getitem__)
    monkeypatch.setattr(policy, "_download_artifact", lambda artifact_id: archive)
    env = dict(
        GITHUB_RUN_ID=str(run),
        BUILD_ARTIFACT_ID=str(ART),
        BUILD_ARTIFACT_DIGEST=policy._digest(archive),
    )
    if mutation == "bytes":
        (tmp_path / "dist" / names[0]).write_bytes(b"other bytes")
    elif mutation == "extra":
        (tmp_path / "dist" / "extra").touch()
    elif mutation == "wrong_run":
        info["workflow_run"]["id"] += 1
    elif mutation == "wrong_digest":
        env["BUILD_ARTIFACT_DIGEST"] = "f" * 64
    if mutation is None:
        policy.verify_upload(SHA, env)
    else:
        with pytest.raises(policy.Denied):
            policy.verify_upload(SHA, env)


def test_green_normal_release_does_not_consult_exception(policy, monkeypatch, tmp_path):
    """Unchanged green-policy releases do not require an exception or signer's key."""
    out = tmp_path / "output"
    monkeypatch.setenv("GITHUB_REPOSITORY", policy.REPO)
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(policy, "check_release_gate", lambda _repo, _sha: {"passed": True})
    monkeypatch.setattr(policy, "_tag_approval", lambda _: pytest.fail("unexpected exception"))
    policy.main([])
    assert out.read_text() == "exception=false\n"


@pytest.mark.parametrize("actors", [None, [{"actor_id": 1, "bypass_mode": "always"}]])
def test_maintainer_preflight_requires_explicitly_empty_tag_bypass_list(policy, actors):
    """Do not rely on the redacted public projection for the no-bypass preflight."""
    rule = _tag_rules(policy)
    rule.pop("bypass_actors")
    if actors is not None:
        rule["bypass_actors"] = actors
    with pytest.raises(policy.Denied, match="ruleset"):
        policy._require_immutable_tags(lambda _: rule, privileged_preflight=True)


def test_upload_reserves_the_entire_job_and_cancellation_window(policy):
    """Refuse an otherwise valid signature if publication could overrun its deadline."""
    cutoff = datetime.fromisoformat(policy.EXPIRES) - timedelta(minutes=20)
    policy._require_upload_window(cutoff - timedelta(seconds=1))
    with pytest.raises(policy.Denied, match="expired"):
        policy._require_upload_window(cutoff)


def test_publication_workflow_keeps_existing_boundaries():
    """The protected publish job cannot start before verified build and attestation."""
    from ruamel.yaml import YAML

    workflow = YAML(typ="safe").load((ROOT / ".github/workflows/publish.yml").read_text())
    assert workflow["on"]["push"]["tags"] == ["v*"]
    build, publish = (workflow["jobs"][name] for name in ("build", "pypi"))
    assert build["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert build["permissions"]["actions"] == publish["permissions"]["actions"] == "read"
    assert "python scripts/check_runtime_090_exception.py" in str(build["steps"])
    assert "actions/attest-build-provenance@" in str(build["steps"])
    assert publish["needs"] == "build"
    assert publish["environment"] == "pypi"
    assert (
        publish["timeout-minutes"]
        == "${{ needs.build.outputs.one_time_exception == 'true' && 15 || 360 }}"
    )
    steps = publish["steps"]
    upload = next(i for i, step in enumerate(steps) if step.get("uses", "").startswith("pypa/"))
    assert steps[upload - 1]["run"] == "python scripts/check_runtime_090_exception.py --upload"
    assert steps[upload]["if"] == "steps.existing.outputs.exists != 'true'"
    assert steps[upload + 1]["run"] == "python scripts/check_pypi_release.py --require"


def test_checkout_must_match_protected_release_and_exact_version(policy, monkeypatch, tmp_path):
    """The local preflight rejects a branch or a previous Runtime version."""
    monkeypatch.setattr(policy, "ROOT", tmp_path)
    monkeypatch.setattr(policy, "command", lambda _: f"{SHA}\n".encode())
    project = tmp_path / "pyproject.toml"
    project.write_text('[project]\nversion = "0.7.3"\n')
    with pytest.raises(policy.Denied, match="exact protected"):
        policy.checkout(api=lambda _: pytest.fail("network not needed for a wrong version"))
    project.write_text('[project]\nversion = "0.9.0"\n')
    branch = {"name": "main", "protected": True, "commit": {"sha": SHA}}
    assert policy.checkout(api={"branches/main": branch}.__getitem__) == SHA
    for changed in ({"protected": False}, {"commit": {"sha": "b" * 40}}, {"name": "candidate"}):
        with pytest.raises(policy.Denied, match="exact protected"):
            policy.checkout(api={"branches/main": branch | changed}.__getitem__)


def test_preflight_uses_committed_inputs_even_with_a_dirty_worktree(
    actual_policy, monkeypatch, tmp_path
):
    """A dirty risk record, version, lock or key cannot change the signed inputs."""
    p = actual_policy
    monkeypatch.setattr(p, "ROOT", tmp_path)
    p.command(["git", "init", "-q", "--template="])
    inputs = {
        "pyproject.toml": b'[project]\nversion = "0.9.0"\n',
        p.RISK_RECORD: b"committed risk explanation",
        p.SIGNERS: b"committed public signer",
        **{name: b"committed lock bytes" for name in p.MANIFESTS},
    }
    for name, contents in inputs.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(contents)
    p.command(["git", "add", "--", *inputs])
    p.command(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "freeze release inputs",
        ]
    )
    sha = p.command(["git", "rev-parse", "HEAD"]).decode().strip()
    fixture = _Fixture(p, sha)
    expected = fixture.payload()
    for name in inputs:
        (tmp_path / name).write_bytes(b"modified in the signing workspace")
    p.command(["git", "add", "--", p.RISK_RECORD])
    (tmp_path / "approval.json").write_text("untracked signing output")

    branch = {"name": "main", "protected": True, "commit": {"sha": sha}}
    assert p.checkout({"branches/main": branch}.__getitem__) == sha
    assert fixture.payload() == expected
    assert expected["risk_record_sha256"] == p._digest(inputs[p.RISK_RECORD])
    assert p._committed(sha, p.SIGNERS) == inputs[p.SIGNERS]


@pytest.mark.parametrize("mode", ["--prepare", "--preflight"])
@pytest.mark.parametrize("minutes_left", [60, 0])
def test_preflight_expiring_during_evidence_validation_writes_nothing(
    policy, monkeypatch, tmp_path, capsys, mode, minutes_left
):
    """Start just before expiry and reject a result that completes at the deadline."""
    e = _Fixture(policy)
    report = e.payload()
    deadline = datetime.fromisoformat(policy.EXPIRES)
    now = deadline - timedelta(hours=1, seconds=1)
    original_observe = policy.observed_payload
    original_accept = policy._accept

    class Clock(datetime):
        @classmethod
        def now(cls, _tz=None):
            return now

    def delayed_evidence(*args):
        nonlocal now
        assert now < deadline
        result = original_observe(*args)
        now = deadline - timedelta(minutes=minutes_left)
        return result

    replies = {"rulesets/24971126": e.rules, f"git/matching-refs/tags/{policy.TAG}": []}
    monkeypatch.setattr(policy, "datetime", Clock)
    monkeypatch.setattr(policy, "checkout", lambda: SHA)
    monkeypatch.setattr(
        policy,
        "gh_api",
        lambda endpoint: replies[endpoint] if endpoint in replies else e.api(endpoint),
    )
    monkeypatch.setattr(policy, "_download_artifact", e.download)
    monkeypatch.setattr(policy, "_require_ordinary_checks", lambda _: None)
    monkeypatch.setattr(policy, "check_release_gate", lambda *_: {})
    monkeypatch.setattr(policy, "observed_payload", delayed_evidence)
    monkeypatch.setattr(
        policy,
        "_accept",
        lambda raw, sha: original_accept(raw, sha, e.api, e.download, _fixture_signature),
    )
    approval, signature = tmp_path / "approval.json", tmp_path / "approval.json.sig"
    approval.write_bytes(policy.canonical(report))
    signature.write_text("fixture signature")
    args = [str(CI), str(CLOUD)] if mode == "--prepare" else [str(approval), str(signature)]
    with pytest.raises(policy.Denied, match="expired"):
        policy.offline_preflight([mode, *args])
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no tag created" not in captured.err


def _observed_snyk_job(policy):
    """Use only public, redacted job step states from the reviewed main run."""
    return {
        **_step(policy.SNYK, "failure"),
        "steps": policy._decode((ROOT / "tests/fixtures/snyk-main-ci-job-steps.json").read_bytes())[
            "steps"
        ],
    }


def test_existing_setup_python_post_skip_matches_real_job_shape(policy):
    """The narrow policy accepts the observed redacted main cleanup pattern."""
    fixture = _Fixture(policy)
    fixture.ci_jobs[policy.SNYK] = _observed_snyk_job(policy)
    policy._require_ci(fixture.ci_jobs)


@pytest.mark.parametrize("unknown_skip", [False, True])
def test_post_skip_never_excuses_failed_setup_or_other_skips(policy, unknown_skip):
    """A post skip has no authority to suppress unrelated failures or incomplete setup."""
    fixture = _Fixture(policy)
    job = _observed_snyk_job(policy)
    fixture.ci_jobs[policy.SNYK] = job
    if unknown_skip:
        job["steps"].append(_step("Post unknown step", "skipped"))
    else:
        job["steps"] = [step for step in job["steps"] if step["name"] != policy.SETUP_PYTHON_STEP]
    with pytest.raises(policy.Denied):
        policy._require_ci(fixture.ci_jobs)


def test_signed_ruleset_snapshot_matches_redacted_view_without_inventing_empty_bypass(policy):
    """Different API offsets and hidden actors do not change the canonical public snapshot."""
    rule = _tag_rules(policy)
    signed = policy._require_immutable_tags(lambda _: rule, privileged_preflight=True)
    rule.pop("bypass_actors")
    rule["updated_at"] = "2026-10-13T04:12:43.246Z"
    assert policy._require_immutable_tags(lambda _: rule) == signed
    rule["updated_at"] = "2026-10-13T04:12:44Z"
    assert policy._require_immutable_tags(lambda _: rule) != signed
    rule["bypass_actors"] = [{"actor_id": 1}]
    with pytest.raises(policy.Denied, match="bypass"):
        policy._require_immutable_tags(lambda _: rule)


@pytest.mark.parametrize(
    "mutation", [None, "unapproved", "wrong_reviewer", "wrong_run", "extra_approval", "no_rule"]
)
def test_pypi_review_must_be_real_for_this_run_and_environment(policy, mutation):
    """A signed tag does not substitute for GitHub's separate environment review."""
    run = 89
    end = f"actions/runs/{run}/approvals"
    replies = _pypi_review(policy, run)
    if mutation == "unapproved":
        replies[end][0]["state"] = "rejected"
    elif mutation == "wrong_reviewer":
        replies[end][0]["user"] = {"id": 3, "login": "other", "type": "User"}
    elif mutation == "wrong_run":
        replies[end] = []
    elif mutation == "extra_approval":
        replies[end] *= 2
    elif mutation == "no_rule":
        replies["environments/pypi"]["protection_rules"] = []
    if mutation is None:
        policy._require_pypi_review(replies.__getitem__, run)
    else:
        with pytest.raises(policy.Denied, match="approval"):
            policy._require_pypi_review(replies.__getitem__, run)


def _original_publish(policy):
    run = 51
    tag = "c" * 40
    original = _Fixture(policy)._run(run, policy.PUBLISH, "failure")
    original["head_branch"] = policy.TAG
    build = {
        **_step("build"),
        "started_at": "2026-12-18T00:00:00Z",
        "completed_at": "2026-12-18T00:03:00Z",
        "steps": [
            _step("Attest the built distributions"),
            _step("Run actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"),
        ],
    }
    files = dict(
        zip(
            policy.DISTRIBUTIONS,
            (b"wheel from attempt one", b"sdist from attempt one"),
            strict=True,
        )
    )
    archive = _archive(files)
    artifact = dict(
        id=ART,
        name="runtime-distributions",
        digest=f"sha256:{policy._digest(archive)}",
        size_in_bytes=len(archive),
        expired=False,
        created_at="2026-12-18T00:02:00Z",
        workflow_run={
            "id": run,
            "head_sha": SHA,
            "repository_id": policy.REPO_ID,
            "head_repository_id": policy.REPO_ID,
        },
    )
    replies = {
        f"actions/runs/{run}/attempts/1": original,
        f"actions/runs/{run}/attempts/1/jobs?per_page=100": {"total_count": 1, "jobs": [build]},
        f"actions/runs/{run}/artifacts?per_page=100": {"total_count": 1, "artifacts": [artifact]},
        f"actions/artifacts/{ART}": artifact,
        "rulesets/24971126": _tag_rules(policy),
        f"git/ref/tags/{policy.TAG}": {"object": {"sha": tag, "type": "tag"}},
        f"git/tags/{tag}": {
            "sha": tag,
            "tag": policy.TAG,
            "message": "annotation is not upload authority",
            "object": {"sha": SHA, "type": "commit"},
        },
    }

    def download(artifact_id):
        assert artifact_id == ART
        return archive

    return run, replies, download, files


def _public_listing(policy, files):
    return {
        "info": {"name": "hermes-plugin-qdrant-memory", "version": policy.VERSION},
        "urls": [
            {
                "filename": name,
                "size": len(data),
                "yanked": False,
                "digests": {"sha256": policy._digest(data)},
            }
            for name, data in files.items()
        ],
    }


@pytest.mark.parametrize(
    "case, status",
    [
        ("two-files", "matching"),
        ("not-observed", "not_observed"),
        ("only-wheel", "partial"),
        ("only-sdist", "partial"),
        ("yanked", "conflict"),
        ("size", "conflict"),
        ("extra", "conflict"),
        ("digest", "conflict"),
        ("duplicate", "conflict"),
    ],
)
def test_read_only_pypi_audit_distinguishes_public_states(policy, case, status):
    """A failed upload can leave zero, one, or both original files publicly visible."""
    run, replies, download, files = _original_publish(policy)
    public = _public_listing(policy, files)
    remote = public["urls"]
    if case == "not-observed":
        public = None
    elif case in {"only-wheel", "only-sdist"}:
        remote.pop(1 if case == "only-wheel" else 0)
    elif case == "yanked":
        remote[0]["yanked"] = True
    elif case == "size":
        remote[0]["size"] += 1
    elif case == "extra":
        remote.append({**remote[0], "filename": "unexpected.whl"})
    elif case == "digest":
        remote[0]["digests"]["sha256"] = "f" * 64
    elif case == "duplicate":
        remote.append(remote[0])

    report = policy.audit_pypi(run, replies.__getitem__, download, lambda: public)
    assert report["status"] == status
    assert report["commit"] == SHA
    assert report["artifact_id"] == ART
    assert set(report["files"]) == set(files)


@pytest.mark.parametrize(
    "case",
    [
        "wrong-run",
        "dispatch",
        "wrong-tag",
        "attempt-two",
        "no-attestation",
        "later-artifact",
        "bad-digest",
    ],
)
def test_pypi_audit_requires_authentic_first_attempt_build(policy, case):
    """Do not compare an unrelated run, unverified package, or a later attempt."""
    run, replies, download, _ = _original_publish(policy)
    first = replies[f"actions/runs/{run}/attempts/1"]
    if case == "wrong-run":
        first["id"] += 1
    elif case == "dispatch":
        first["event"] = "workflow_dispatch"
    elif case == "wrong-tag":
        first["head_sha"] = "b" * 40
    elif case == "attempt-two":
        first["run_attempt"] = 2
    elif case == "no-attestation":
        replies[f"actions/runs/{run}/attempts/1/jobs?per_page=100"]["jobs"][0]["steps"][0][
            "conclusion"
        ] = "skipped"
    elif case == "later-artifact":
        replies[f"actions/artifacts/{ART}"]["created_at"] = "2026-12-18T00:03:01Z"
    elif case == "bad-digest":
        replies[f"actions/artifacts/{ART}"]["digest"] = f"sha256:{'f' * 64}"
    with pytest.raises(policy.Denied):
        policy.audit_pypi(
            run, replies.__getitem__, download, lambda: pytest.fail("untrusted build")
        )


@pytest.mark.parametrize("case", ["matching", "offline", "misidentified", "empty-listing"])
def test_pypi_audit_cli_is_read_only_and_never_confirms_missing_evidence(
    policy, monkeypatch, tmp_path, capsys, case
):
    """Read-only recovery cannot invoke write authorization, even on a later run."""
    run, replies, download, files = _original_publish(policy)
    monkeypatch.setattr(policy, "gh_api", replies.__getitem__)
    monkeypatch.setattr(policy, "_download_artifact", download)
    monkeypatch.setattr(policy, "verify_upload", lambda *_: pytest.fail("write policy invoked"))
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")

    def public():
        if case == "offline":
            raise OSError("unavailable")
        result = _public_listing(policy, files)
        if case == "misidentified":
            result["info"]["version"] = "0.8.0"
        if case == "empty-listing":
            result["urls"] = []
        return result

    monkeypatch.setattr(policy, "_read_public_pypi", public)
    if case == "matching":
        policy.main(["--audit-pypi", str(run)])
    else:
        with pytest.raises(SystemExit) as stopped:
            policy.main(["--audit-pypi", str(run)])
        assert stopped.value.code == 1
    status = policy._decode(capsys.readouterr().out)["status"]
    assert status == ("matching" if case == "matching" else "inconclusive")
    assert not output.exists()


@pytest.mark.parametrize(
    "code,target,absent",
    [
        (404, None, True),
        (404, "https://elsewhere.invalid/file", False),
        (302, None, False),
        (503, None, False),
    ],
)
def test_public_audit_never_treats_redirects_or_outages_as_absence(
    policy, monkeypatch, code, target, absent
):
    """Read the exact official URL; only a 404 from that URL is not_observed."""
    expected = "https://pypi.org/pypi/hermes-plugin-qdrant-memory/0.9.0/json"

    class Opener:
        def open(self, url, *, timeout):
            assert url == expected
            assert timeout == 30
            raise urllib.error.HTTPError(target or url, code, "fixture", None, None)

    def build_opener(handler):
        assert (
            handler.redirect_request(None, None, 302, "", {}, "https://elsewhere.invalid") is None
        )
        return Opener()

    monkeypatch.setattr(policy.urllib.request, "build_opener", build_opener)
    if absent:
        assert policy._read_public_pypi() is None
    else:
        with pytest.raises(urllib.error.HTTPError):
            policy._read_public_pypi()
