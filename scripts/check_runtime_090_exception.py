"""Verify a separately signed, one-release HTTPX risk acceptance. Default: deny."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from check_release_gate import REQUIRED_WORKFLOWS, check_release_gate
from snyk_evidence import HTTPX_090_FINDING

ROOT = Path(__file__).resolve().parents[1]
REPO = "cnkang/hermes-plugin-qdrant-memory"
REPO_ID = 1406620757
MAINTAINER_ID = 555836
PYPI_ENVIRONMENT_ID = 24139542509
VERSION = "0.9.0"
TAG = f"v{VERSION}"
EXPIRES = "2027-01-04T12:00:00Z"
NAMESPACE = "qdrant-memory-runtime-090-risk"
SIGNERS = "scripts/keys/runtime-090-approval-signers"
RISK_RECORD = "docs/design/httpx-090-risk.md"
PUBLISH = (382884977, ".github/workflows/publish.yml")
DISTRIBUTIONS = (
    f"hermes_plugin_qdrant_memory-{VERSION}-py3-none-any.whl",
    f"hermes_plugin_qdrant_memory-{VERSION}.tar.gz",
)
CI = (376001873, ".github/workflows/ci.yml")
CLOUD = (376136208, ".github/workflows/cloud-smoke.yml")
SNYK = "Snyk dependency security"
SECURITY_GATE = "Required security scan gate"
PASSED_CI_JOBS = {
    "Resolve Hermes compatibility revisions",
    "Host pin compatibility (latest-stable, Python 3.11)",
    "Behavior contracts (latest-stable, Python 3.11)",
    "Ruff lint and format",
    "Host pin compatibility (minimum, Python 3.11)",
    "Host pin compatibility (latest-main, Python 3.11)",
    "Behavior contracts (minimum, Python 3.11)",
    "Behavior contracts (latest-main, Python 3.11)",
    "Python compatibility (Python 3.15)",
    "MCP SDK 1.x and 2.x protocol coverage",
    "Codex Windows security (Python 3.11, pywin32 312)",
    "Codex Windows security (Python 3.14, pywin32 311)",
    "Codex Windows security (Python 3.14, pywin32 312)",
    "Dependency lock policy",
    "Workflow security analysis",
    "Secret scan",
    "SonarCloud quality gate",
    "Snyk code security",
}
FAILED_SCAN_STEPS = {"Scan dependencies", "Scan optional CPU dependencies"}
# These steps are conditional on a successful preceding scan in the existing workflow.
SKIPPED_MONITORS = {
    "Monitor main dependency snapshot",
    "Monitor main optional CPU dependency snapshot",
}
# Existing post hooks can be skipped on the failed Snyk job, but not the setup steps.
SETUP_PYTHON_STEP = "Run actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
CONDITIONAL_POSTS = {
    "Post Check out Hermes dependency manager": "Check out Hermes dependency manager",
    f"Post {SETUP_PYTHON_STEP}": SETUP_PYTHON_STEP,
}
MANIFESTS = ("requirements.txt", "requirements-local.txt")


class Denied(ValueError):
    """Invalid, unavailable, or unauthorized evidence."""


def _require(ok, message):
    if not ok:
        raise Denied(message)


def _json_object(items):
    value = dict(items)
    _require(len(value) == len(items), "duplicate JSON keys")
    return value


def _reject_constant(_value):
    raise Denied("non-JSON numeric constant")


def _decode(raw):
    return json.loads(raw, object_pairs_hook=_json_object, parse_constant=_reject_constant)


def canonical(value):
    """The exact UTF-8 bytes a maintainer must sign."""
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _integer(value):
    return type(value) is int and value > 0


def _hex_value(value, size=64):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{size}}}", value) is not None


def command(args, **kwargs):
    """Never print a subprocess response or an authorization payload on error."""
    return subprocess.check_output(args, cwd=ROOT, stderr=subprocess.DEVNULL, timeout=45, **kwargs)


def _committed(sha, name):
    """Read a known policy input from the commit, not its writable checkout."""
    _require(_hex_value(sha, 40), "invalid committed input revision")
    return command(["git", "cat-file", "blob", f"{sha}:{name}"])


def gh_api(endpoint):
    """Typed callers use only fixed repository-scoped API endpoints."""
    return _decode(command(["gh", "api", f"repos/{REPO}/{endpoint}"]))


def _check_run(api, run_id, sha, workflow, conclusion):
    _require(_integer(run_id), "invalid run ID")
    matching = api(f"actions/workflows/{workflow[0]}/runs?head_sha={sha}&branch=main&event=push")
    _require(
        matching["total_count"] == 1 and [v["id"] for v in matching["workflow_runs"]] == [run_id],
        "missing or ambiguous exact main workflow",
    )
    run = api(f"actions/runs/{run_id}")
    _require(
        run["id"] == run_id
        and run["workflow_id"] == workflow[0]
        and run["path"] == workflow[1]
        and run["repository"]["id"] == run["head_repository"]["id"] == REPO_ID
        and run["head_repository"]["full_name"] == REPO
        and run["head_sha"] == sha
        and run["event"] == "push"
        and run["head_branch"] == "main"
        and run["status"] == "completed"
        and run["conclusion"] == conclusion
        and _integer(run["run_attempt"]),
        "workflow is not the expected completed main push",
    )
    return run["run_attempt"]


def _indexed(items):
    by_name = {item["name"]: item for item in items}
    _require(len(by_name) == len(items), "duplicate check names")
    return by_name


def _jobs(api, run, attempt):
    data = api(f"actions/runs/{run}/attempts/{attempt}/jobs?per_page=100")
    _require(data["total_count"] == len(data["jobs"]), "incomplete job results")
    result = _indexed(data["jobs"])
    _require(all(v["status"] == "completed" for v in result.values()), "unfinished job")
    return result


def _completed_steps(job):
    result = _indexed(job["steps"])
    _require(all(s["status"] == "completed" for s in result.values()), "unfinished step")
    return {k: s["conclusion"] for k, s in result.items()}


def _require_ci(job_map):
    expected = {name: "success" for name in PASSED_CI_JOBS}
    expected.update(
        {
            "Optional lint compatibility probe": "skipped",
            "Dependency review": "skipped",
            SNYK: "failure",
            SECURITY_GATE: "failure",
        }
    )
    _require(
        {k: v["conclusion"] for k, v in job_map.items()} == expected,
        "unexpected CI job set or conclusion",
    )
    steps = _completed_steps(job_map[SNYK])
    _require(
        FAILED_SCAN_STEPS
        | SKIPPED_MONITORS
        | {
            "Require Snyk credentials",
            "Install and verify optional CPU security snapshot",
            "Record both completed dependency scans",
            "Upload dependency evidence only",
        }
        <= steps.keys(),
        "authenticated scan steps missing",
    )
    for name, outcome in steps.items():
        if name in FAILED_SCAN_STEPS:
            _require(outcome == "failure", "expected a recorded Snyk scan failure")
        elif name in SKIPPED_MONITORS:
            _require(outcome == "skipped", "unexpected Snyk monitor result")
        elif name in CONDITIONAL_POSTS and outcome == "skipped":
            _require(
                steps.get(CONDITIONAL_POSTS[name]) == "success", "post-step setup did not succeed"
            )
        else:
            _require(outcome == "success", "unexpected Snyk prerequisite or evidence step")
    source = _completed_steps(job_map["Snyk code security"])
    _require(
        source.get("Require Snyk credentials") == source.get("Scan source") == "success",
        "authenticated Snyk Code did not pass",
    )
    gate = _completed_steps(job_map[SECURITY_GATE])
    _require(
        gate.get("Require successful tests and authenticated scans") == "failure",
        "original gate failure was not recorded",
    )


def _require_cloud(job_map):
    job = job_map["Authenticated Cloud integration"]
    _require(job["conclusion"] == "success", "authenticated Cloud job failed")
    steps = _completed_steps(job)
    for name in (
        "Prepare scoped Cloud parameters",
        "Build isolated dependencies through PM",
        "Exercise authenticated Cloud",
        "Remove scoped credentials",
    ):
        _require(steps.get(name) == "success", "authenticated Cloud exercise did not run")


def artifact(api, download, run, sha, name, limit, file_names, *, created_during=None):
    """Read the unique GitHub artifact for this run; never extract files."""
    listing = api(f"actions/runs/{run}/artifacts?per_page=100")
    _require(listing["total_count"] == len(listing["artifacts"]), "incomplete artifact listing")
    matches = [item for item in listing["artifacts"] if item["name"] == name]
    _require(len(matches) == 1 and _integer(matches[0]["id"]), "missing or ambiguous artifact")
    info = api(f"actions/artifacts/{matches[0]['id']}")
    source = info["workflow_run"]
    d = info["digest"].removeprefix("sha256:")
    _require(
        info["id"] == matches[0]["id"]
        and info["name"] == name
        and info["expired"] is False
        and info["digest"] == f"sha256:{d}"
        and _hex_value(d)
        and 0 < info["size_in_bytes"] <= limit
        and source["id"] == run
        and source["head_sha"] == sha
        and source["repository_id"] == source["head_repository_id"] == REPO_ID,
        "artifact identity, size, or retention mismatch",
    )
    if created_during:
        created = datetime.fromisoformat(info["created_at"])
        start, end = (datetime.fromisoformat(t) for t in created_during)
        _require(
            all(t.utcoffset() is not None for t in (start, created, end))
            and start <= created <= end,
            "artifact is not from the original build job",
        )

    raw = download(info["id"])
    _require(len(raw) <= limit and _digest(raw) == d, "artifact archive digest mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = _indexed(
            [{"name": member.filename, "member": member} for member in archive.infolist()]
        )
        _require(set(members) == set(file_names), "unexpected artifact archive members")
        _require(
            sum(v["member"].file_size for v in members.values()) <= limit,
            "artifact expansion exceeds limit",
        )
        return info["id"], d, {key: archive.read(v["member"]) for key, v in members.items()}


def _download_artifact(artifact_id):
    return command(["gh", "api", f"repos/{REPO}/actions/artifacts/{artifact_id}/zip"])


def _receipt_paths(raw, sha, run, attempt):
    report = _decode(raw)
    expected = {
        "schema": 3,
        "repository": REPO,
        "event_name": "push",
        "ref": "refs/heads/main",
        "sha": sha,
        "workflow_ref": f"{REPO}/{CI[1]}@refs/heads/main",
        "workflow_sha": sha,
        "run_id": str(run),
        "run_attempt": str(attempt),
        "version": VERSION,
    }
    _require(
        set(report) == set(expected) | {"scans"}
        and all(report[k] == v for k, v in expected.items()),
        "dependency evidence does not match the approved workflow",
    )
    _require(
        type(report["schema"]) is int
        and isinstance(report["scans"], list)
        and len(report["scans"]) == len(MANIFESTS),
        "invalid two-scan receipt",
    )
    paths = {}
    for name, scan in zip(MANIFESTS, report["scans"], strict=True):
        observed = scan["paths_sha256"]
        _require(
            set(scan)
            == {
                "manifest",
                "manifest_sha256",
                "target_file_reported",
                "display_target_file_reported",
                "exit_code",
                "dependency_count",
                "only_httpx_090_finding",
                "paths_sha256",
            }
            and scan["manifest"] == name
            and scan["manifest_sha256"] == _digest(_committed(sha, name))
            and type(scan["exit_code"]) is int
            and scan["exit_code"] == 1
            and _integer(scan["dependency_count"])
            and type(scan["target_file_reported"]) is bool
            and type(scan["display_target_file_reported"]) is bool
            and (scan["target_file_reported"] or scan["display_target_file_reported"])
            and scan["only_httpx_090_finding"] is True
            and isinstance(observed, list)
            and observed
            and all(_hex_value(x) for x in observed)
            and sorted(set(observed)) == observed,
            "scan target or sole approved dependency finding does not match",
        )
        paths[name] = observed
    return paths


def observed_payload(api, download, sha, ci_run, cloud_run):
    """Build the only record that this policy could approve from trusted evidence."""
    _require(_hex_value(sha, 40), "invalid release commit")
    ci_attempt = _check_run(api, ci_run, sha, CI, "failure")
    _require_ci(_jobs(api, ci_run, ci_attempt))
    cloud_attempt = _check_run(api, cloud_run, sha, CLOUD, "success")
    _require_cloud(_jobs(api, cloud_run, cloud_attempt))
    name = f"runtime-snyk-evidence-{ci_run}-{ci_attempt}"
    artifact_id, archive_sha, data = artifact(
        api, download, ci_run, sha, name, 64 * 1024, ("snyk-evidence.json",)
    )
    return {
        "schema": 1,
        "repository": REPO,
        "version": VERSION,
        "sha": sha,
        "expires_at": EXPIRES,
        "finding": HTTPX_090_FINDING,
        "tag_ruleset_sha256": _require_immutable_tags(api),
        "risk_record_sha256": _digest(_committed(sha, RISK_RECORD)),
        "ci": {
            "run_id": ci_run,
            "attempt": ci_attempt,
            "artifact_id": artifact_id,
            "archive_sha256": archive_sha,
            "paths": _receipt_paths(data["snyk-evidence.json"], sha, ci_run, ci_attempt),
        },
        "cloud": {"run_id": cloud_run, "attempt": cloud_attempt},
    }


def _unexpired(now=None):
    _require((now or datetime.now(UTC)) < datetime.fromisoformat(EXPIRES), "exception expired")


def _require_upload_window(now=None):
    """Reserve the entire 15-minute protected job plus five minutes for cancellation."""
    _unexpired((now or datetime.now(UTC)) + timedelta(minutes=20))


def _require_preflight_window():
    """Reserve 40 minutes for the build and human review before upload admission."""
    _require_upload_window(datetime.now(UTC) + timedelta(minutes=40))


def _verify_signature(payload, signature, signers=None):
    _require(
        isinstance(signature, str)
        and signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
        and len(signature) < 8192,
        "invalid approval signature",
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "approval.sig"
        path.write_text(signature, encoding="ascii")
        if signers is None:
            signers = Path(tmp) / "allowed_signers"
            signers.write_bytes(_committed(payload["sha"], SIGNERS))
        command(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(signers),
                "-I",
                "cnkang",
                "-n",
                NAMESPACE,
                "-s",
                str(path),
            ],
            input=canonical(payload),
        )


def _accept(raw, sha, api=gh_api, download=_download_artifact, verifier=_verify_signature):
    _unexpired()
    _require(len(raw) <= 16 * 1024, "approval record too large")
    envelope = _decode(raw)
    _require(
        isinstance(envelope, dict) and set(envelope) == {"approval", "signature"},
        "invalid approval record",
    )
    approval = envelope["approval"]
    _require(
        isinstance(approval, dict)
        and approval.get("sha") == sha
        and approval.get("repository") == REPO
        and approval.get("version") == VERSION
        and approval.get("finding") == HTTPX_090_FINDING
        and approval.get("expires_at") == EXPIRES,
        "approval scope mismatch",
    )
    verifier(approval, envelope["signature"])
    expected = observed_payload(
        api, download, sha, approval["ci"]["run_id"], approval["cloud"]["run_id"]
    )
    _require(
        canonical(approval) == canonical(expected),
        "signed approval does not match current exact evidence",
    )
    _unexpired()


def checkout(api=gh_api):
    """Require the actual 0.9.0 checkout at the current protected main tip."""
    sha = command(["git", "rev-parse", "HEAD"]).decode().strip()
    p = tomllib.loads(_committed(sha, "pyproject.toml").decode("utf-8"))
    error = "exception requires the exact protected 0.9.0 main checkout"
    _require(p["project"]["version"] == VERSION, error)
    branch = api("branches/main")
    _require(
        branch["name"] == "main" and branch["protected"] is True and branch["commit"]["sha"] == sha,
        error,
    )
    return sha


def _tag_approval(sha, api=gh_api, env=os.environ):
    _require(
        env.get("GITHUB_REPOSITORY") == REPO
        and env.get("GITHUB_REPOSITORY_ID") == str(REPO_ID)
        and env.get("GITHUB_EVENT_NAME") == "push"
        and env.get("GITHUB_REF") == f"refs/tags/{TAG}"
        and env.get("GITHUB_REF_PROTECTED") == "true"
        and env.get("GITHUB_WORKFLOW_REF")
        == f"{REPO}/.github/workflows/publish.yml@refs/tags/{TAG}"
        and env.get("GITHUB_SHA") == sha
        and env.get("GITHUB_RUN_ATTEMPT") == "1",
        "exception requires the first formal release-tag push",
    )
    return _protected_tag(sha, api)


def _protected_tag(sha, api):
    ref = api(f"git/ref/tags/{TAG}")["object"]
    _require(
        ref["type"] == "tag" and _hex_value(ref["sha"], 40),
        "risk approval must be in an annotated tag",
    )
    tag = api(f"git/tags/{ref['sha']}")
    _require(
        tag["sha"] == ref["sha"]
        and tag["tag"] == TAG
        and tag["object"]["type"] == "commit"
        and tag["object"]["sha"] == sha,
        "release tag target mismatch",
    )
    return ref["sha"], tag["message"].encode()


def _require_immutable_tags(api, *, privileged_preflight=False):
    rule = api("rulesets/24971126")
    _require(
        rule["id"] == 24971126
        and rule["source"] == REPO
        and rule["source_type"] == "Repository"
        and rule["target"] == "tag"
        and rule["enforcement"] == "active"
        and rule["conditions"]["ref_name"] == {"include": ["refs/tags/v*"], "exclude": []}
        and {"update", "deletion"} <= {v["type"] for v in rule["rules"]},
        "cannot verify the immutable release-tag ruleset",
    )
    if "bypass_actors" in rule:
        _require(rule["bypass_actors"] == [], "release ruleset has bypass actors")
    else:
        # Read-only API views can hide this field. Only a privileged preflight can
        # prove that list empty. A runner must match the signed public snapshot.
        _require(
            not privileged_preflight, "privileged preflight cannot see tag ruleset bypass actors"
        )
    updated = datetime.fromisoformat(rule["updated_at"])
    _require(updated.utcoffset() is not None, "invalid immutable-tag ruleset timestamp")
    return _digest(
        canonical(
            {
                "id": rule["id"],
                "source": rule["source"],
                "target": rule["target"],
                "enforcement": rule["enforcement"],
                "conditions": rule["conditions"],
                "rules": sorted(rule["rules"], key=canonical),
                "updated_at": updated.astimezone(UTC).isoformat(),
            }
        )
    )


def _require_pypi_review(api, run):
    environment = api("environments/pypi")
    expected = {"id": MAINTAINER_ID, "login": "cnkang", "type": "User"}
    _require(
        environment["id"] == PYPI_ENVIRONMENT_ID and environment["name"] == "pypi",
        "unexpected PyPI approval environment",
    )
    reviewers = [
        r["reviewers"] for r in environment["protection_rules"] if r["type"] == "required_reviewers"
    ]
    _require(
        len(reviewers) == 1
        and len(reviewers[0]) == 1
        and reviewers[0][0]["type"] == "User"
        and all(reviewers[0][0]["reviewer"][key] == value for key, value in expected.items()),
        "PyPI maintainer approval configuration changed",
    )
    history = api(f"actions/runs/{run}/approvals")
    _require(isinstance(history, list), "invalid PyPI approval history")
    decisions = [
        item
        for item in history
        if any(
            env["id"] == PYPI_ENVIRONMENT_ID and env["name"] == "pypi"
            for env in item["environments"]
        )
    ]
    _require(
        len(decisions) == 1
        and decisions[0]["state"] == "approved"
        and all(decisions[0]["user"][k] == v for k, v in expected.items()),
        "original PyPI environment approval is missing or ambiguous",
    )


def verify_upload(sha, env=os.environ):
    """Bind distribution bytes to this same publish run's build output."""
    names = DISTRIBUTIONS
    run = int(env["GITHUB_RUN_ID"])
    _require(_integer(run), "invalid publishing run")
    _require_pypi_review(gh_api, run)
    artifact_id, archive_sha, built = artifact(
        gh_api, _download_artifact, run, sha, "runtime-distributions", 4 * 1024 * 1024, names
    )
    _require(
        str(artifact_id) == env["BUILD_ARTIFACT_ID"]
        and archive_sha == env["BUILD_ARTIFACT_DIGEST"],
        "publication artifact was not this run's build output",
    )
    dist = ROOT / "dist"
    _require(
        {p.name for p in dist.iterdir()} == set(names), "unexpected downloaded distribution files"
    )
    for name, original in built.items():
        path = dist / name
        _require(
            not path.is_symlink()
            and path.is_file()
            and path.stat().st_size == len(original)
            and path.read_bytes() == original,
            "downloaded distribution differs from attested build output",
        )


class _NoPypiRedirect(urllib.request.HTTPRedirectHandler):
    """Keep this read-only check on the exact official metadata URL."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def _read_public_pypi():
    """Read only the fixed public version metadata, without treating outages as absence."""
    url = f"https://pypi.org/pypi/hermes-plugin-qdrant-memory/{VERSION}/json"
    opener = urllib.request.build_opener(_NoPypiRedirect())
    try:
        with opener.open(url, timeout=30) as response:
            _require(response.geturl() == url, "unexpected PyPI metadata redirect")
            raw = response.read(1024 * 1024 + 1)
            _require(len(raw) <= 1024 * 1024, "public PyPI metadata exceeds limit")
            return _decode(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and exc.url == url:
            return None
        raise


def _compare_public_pypi(release, expected):
    """Compare exactly the original two trusted build files, never a rebuilt artifact."""
    if release is None:
        return "not_observed", {name: "missing" for name in expected}
    info = release["info"]
    _require(
        info["name"] == "hermes-plugin-qdrant-memory" and info["version"] == VERSION,
        "public PyPI package identity mismatch",
    )
    urls = release["urls"]
    _require(isinstance(urls, list) and urls, "invalid public PyPI file listing")
    files = {item["filename"]: item for item in urls}
    states = {}
    for name, data in expected.items():
        if name not in files:
            states[name] = "missing"
        else:
            observed = files[name]
            states[name] = (
                "matching"
                if observed["yanked"] is False
                and observed["size"] == len(data)
                and observed["digests"]["sha256"] == _digest(data)
                else "conflict"
            )
    if len(files) != len(urls) or set(files) - expected.keys() or "conflict" in states.values():
        return "conflict", states
    return ("partial" if "missing" in states.values() else "matching"), states


def audit_pypi(run, api, download, read_public):
    """Read-only incident verification against the immutable first release build."""
    _require(_integer(run), "invalid publishing run")
    original = api(f"actions/runs/{run}/attempts/1")
    sha = original["head_sha"]
    _require(
        original["id"] == run
        and original["workflow_id"] == PUBLISH[0]
        and original["path"] == PUBLISH[1]
        and original["event"] == "push"
        and original["head_branch"] == TAG
        and original["status"] == "completed"
        and type(original["run_attempt"]) is int
        and original["run_attempt"] == 1
        and original["repository"]["id"] == original["head_repository"]["id"] == REPO_ID
        and original["head_repository"]["full_name"] == REPO
        and _hex_value(sha, 40),
        "not the completed original release-tag publish attempt",
    )
    _require_immutable_tags(api)
    _protected_tag(sha, api)
    build = _jobs(api, run, 1)["build"]
    steps = _completed_steps(build)
    _require(
        build["conclusion"] == "success"
        and steps.get("Attest the built distributions") == "success"
        and steps.get("Run actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9")
        == "success",
        "missing original build attestation or distribution upload",
    )
    artifact_id, digest, expected = artifact(
        api,
        download,
        run,
        sha,
        "runtime-distributions",
        4 * 1024 * 1024,
        DISTRIBUTIONS,
        created_during=(build["started_at"], build["completed_at"]),
    )
    status, states = _compare_public_pypi(read_public(), expected)
    return {
        "status": status,
        "run_id": run,
        "commit": sha,
        "artifact_id": artifact_id,
        "archive_sha256": digest,
        "files": {
            name: {"status": states[name], "expected_sha256": _digest(data)}
            for name, data in expected.items()
        },
    }


def _audit_pypi_cli(argv):
    """The incident check emits observations, never an upload authorization or CI output."""
    try:
        _require(len(argv) == 1 and argv[0].isascii() and argv[0].isdecimal(), "provide a run ID")
        report = audit_pypi(int(argv[0]), gh_api, _download_artifact, _read_public_pypi)
    except Denied as exc:
        report = {"status": "inconclusive", "reason": str(exc)}
    except (
        AttributeError,
        RecursionError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ):
        report = {
            "status": "inconclusive",
            "reason": "invalid or unavailable verification evidence",
        }
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["status"] != "matching":
        raise SystemExit(1)


def _require_ordinary_checks(report):
    # Only the CI run containing the independently evaluated dependency scan can differ.
    _require(
        set(report["workflows"]) == set(REQUIRED_WORKFLOWS)
        and report["workflows"]["CI"]["status"] == "failed"
        and all(
            name == "CI" or value["status"] == "success"
            for name, value in report["workflows"].items()
        ),
        "ordinary release workflow requirements did not pass",
    )


def offline_preflight(argv):
    """Prepare or verify external approval. This mode cannot initiate publication."""
    _require(
        len(argv) == 3 and argv[0] in {"--prepare", "--preflight"},
        "use --prepare CI_RUN CLOUD_RUN or --preflight APPROVAL_JSON SSH_SIGNATURE",
    )
    sha = checkout()
    _require_preflight_window()
    _require_immutable_tags(gh_api, privileged_preflight=True)
    existing = gh_api(f"git/matching-refs/tags/{TAG}")
    _require(
        isinstance(existing, list) and not any(v["ref"] == f"refs/tags/{TAG}" for v in existing),
        "release tag already exists; preflight must precede tagging",
    )
    _require_ordinary_checks(check_release_gate(REPO, sha))
    if argv[0] == "--prepare":
        _require(argv[1].isdecimal() and argv[2].isdecimal(), "run IDs must be decimal")
        proposal = observed_payload(gh_api, _download_artifact, sha, int(argv[1]), int(argv[2]))
        _require_preflight_window()
        sys.stdout.buffer.write(canonical(proposal))
    else:
        payload, signature = map(Path, argv[1:])
        _require(
            payload.stat().st_size < 8192 and signature.stat().st_size < 8192,
            "approval or signature exceeds limit",
        )
        raw = payload.read_bytes()
        approval = _decode(raw)
        _require(canonical(approval) == raw, "the approval must use the prepared canonical bytes")
        envelope = canonical(
            {"approval": approval, "signature": signature.read_text(encoding="ascii")}
        )
        _accept(envelope, sha)
        _require_preflight_window()
        print(
            "Signed one-time approval and exact main evidence verified; no tag created.",
            file=sys.stderr,
        )
        sys.stdout.buffer.write(envelope)


def main(argv):
    """Use the regular gate, or verify the sole signed release exception."""
    if argv[:1] == ["--audit-pypi"]:
        _audit_pypi_cli(argv[1:])
        return
    if argv and argv != ["--upload"]:
        offline_preflight(argv)
        return
    if argv:
        evaluated = os.environ["BUILD_EXCEPTION"]
        _require(evaluated in {"true", "false"}, "missing build policy decision")
        if evaluated == "true":
            sha = checkout()
            _require_ordinary_checks(check_release_gate(REPO, sha))
            tag_object, approval = _tag_approval(sha)
            _require(
                tag_object == os.environ["BUILD_TAG_OBJECT"], "tag approval changed after the build"
            )
            _accept(approval, sha)
            verify_upload(sha)
            _require_upload_window()
        return

    repo, sha = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    report = check_release_gate(repo, sha)
    print(json.dumps(report, indent=2, sort_keys=True))
    tag_object = ""
    if not report["passed"]:
        _require_ordinary_checks(report)
        _require(checkout() == sha, "checked-out release commit mismatch")
        tag_object, approval = _tag_approval(sha)
        _accept(approval, sha)
        print(
            "One-time signed 0.9.0 decision validated. Authenticated scan failures are unchanged."
        )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"exception={'false' if report['passed'] else 'true'}\n")
        if tag_object:
            output.write(f"tag_object={tag_object}\n")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Denied as exc:
        raise SystemExit(f"Release authorization denied: {exc}") from None
    except (
        AttributeError,
        RecursionError,
        ValueError,
        TypeError,
        KeyError,
        OSError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ):
        raise SystemExit(
            "Release authorization denied: malformed or unavailable evidence"
        ) from None
