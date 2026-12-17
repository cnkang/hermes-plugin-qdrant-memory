"""Exercise the one-time release policy with synthetic receipts and ephemeral keys."""

from __future__ import annotations

import importlib
import io
import shutil
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
CI = 11
CLOUD = 12
ART = 13
NAME = f"runtime-snyk-evidence-{CI}-1"


@pytest.fixture
def policy(monkeypatch):
    """Import as the workflow does and isolate the test date."""
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("check_runtime_080_exception")
    monkeypatch.setattr(module, "EXPIRES", "2099-01-01T00:00:00Z")
    return module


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

    def __init__(self, policy):
        self.p = policy
        self.rules = _tag_rules(policy)
        self.reports = [
            {
                "manifest": name,
                "manifest_sha256": policy._digest((ROOT / name).read_bytes()),
                "target_file_reported": False,
                "display_target_file_reported": True,
                "exit_code": 1,
                "dependency_count": 1,
                "only_httpx_080_finding": True,
                "paths_sha256": [str(n) * 64],
            }
            for n, name in enumerate(policy.MANIFESTS, start=1)
        ]
        self.receipt = dict(
            schema=2,
            repository=policy.REPO,
            event_name="push",
            ref="refs/heads/main",
            sha=SHA,
            workflow_ref=f"{policy.REPO}/{policy.CI[1]}@refs/heads/main",
            workflow_sha=SHA,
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
                head_sha=SHA,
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
            head_sha=SHA,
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
        query = f"head_sha={SHA}&branch=main&event=push"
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
        return self.p.observed_payload(self.api, self.download, SHA, CI, CLOUD)


def _fixture_signature(payload, signature):
    """Keep metadata tests independent from the cryptographic implementation."""
    assert payload["sha"] == SHA and signature == "fixture signature"


def _accept(p, fixture, approval):
    raw = p.canonical({"approval": approval, "signature": "fixture signature"})
    p._accept(raw, SHA, fixture.api, fixture.download, _fixture_signature)


def test_exact_approval_with_two_genuine_scans(policy):
    """Only the approved, complete failed workflow can satisfy this one-time rule."""
    e = _Fixture(policy)
    approval = e.payload()
    assert approval["finding"] == policy.HTTPX_080_FINDING
    assert approval["version"] == "0.8.0"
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
                "more_findings": ("only_httpx_080_finding", False),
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
        ("version", "0.8.1"),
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
    with pytest.raises(policy.Denied, match="target"):
        policy._tag_approval(SHA, replies.__getitem__, _tag_env(policy))


@pytest.mark.parametrize("mutation", [None, "bytes", "extra", "wrong_run", "wrong_digest"])
def test_upload_rechecks_the_same_build_bytes(policy, tmp_path, monkeypatch, mutation):
    """A clean environment approval is not proof of artifact identity."""
    names = (
        "hermes_plugin_qdrant_memory-0.8.0-py3-none-any.whl",
        "hermes_plugin_qdrant_memory-0.8.0.tar.gz",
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


def test_publication_workflow_keeps_existing_boundaries():
    """The protected publish job cannot start before verified build and attestation."""
    from ruamel.yaml import YAML

    workflow = YAML(typ="safe").load((ROOT / ".github/workflows/publish.yml").read_text())
    assert workflow["on"]["push"]["tags"] == ["v*"]
    build, publish = (workflow["jobs"][name] for name in ("build", "pypi"))
    assert build["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert build["permissions"]["actions"] == publish["permissions"]["actions"] == "read"
    assert "python scripts/check_runtime_080_exception.py" in str(build["steps"])
    assert "actions/attest-build-provenance@" in str(build["steps"])
    assert publish["needs"] == "build" and publish["environment"] == "pypi"
    steps = publish["steps"]
    upload = next(i for i, step in enumerate(steps) if step.get("uses", "").startswith("pypa/"))
    assert steps[upload - 1]["run"] == "python scripts/check_runtime_080_exception.py --upload"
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
    project.write_text('[project]\nversion = "0.8.0"\n')
    branch = {"name": "main", "protected": True, "commit": {"sha": SHA}}
    assert policy.checkout(api={"branches/main": branch}.__getitem__) == SHA
    for changed in ({"protected": False}, {"commit": {"sha": "b" * 40}}, {"name": "candidate"}):
        with pytest.raises(policy.Denied, match="exact protected"):
            policy.checkout(api={"branches/main": branch | changed}.__getitem__)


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
