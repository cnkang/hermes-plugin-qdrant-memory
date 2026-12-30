# CI services

## Optional CPU dependency snapshot

The Linux Python 3.11 CPU lane installs `requirements-local.txt` with hashes
before the optional provider tests, without requiring Snyk credentials. This
checks the same frozen snapshot used by the security job, including Dependabot
PRs. Resolving `.[local]` alone does not validate that snapshot. All CPU lanes
also run `pip check` after installing their test dependencies.

FastEmbed 0.10.0 keeps upstream support for Pillow 13, which contains fixes for
advisories in Pillow 12.3.0. The optional CPU snapshot pins the official 0.10.0
wheel hashes. CI installs that package directly, requires Pillow 13.0.0, and
runs `pip check`. No local metadata patch or compatibility wheel is needed.
The provider accepts exactly FastEmbed 0.10.0, and its pipeline identity includes
that pinned backend version.

All three CPU CI lanes run the provider contracts on pull requests and pushes to
`main`. Real offline CPU model acceptance, including CRUD, restart, retrieval and
MCP, runs weekly and through manual dispatch. The Linux Python 3.11
security job installs and scans the same hash-checked snapshot on `main`. Hub
stays at 1.33.0: upgrading it to 2 is a separate compatibility change.

For an equivalent disposable local check:

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements-local.txt
python -m pip install --only-binary=:all: '.[mcp,local]' 'Pillow==13.0.0' 'pytest>=8,<10'
python -m pip check
```

Security scans remain authoritative for their configured gate. Findings are not
automatically ignored. The offline model acceptance continues to verify the
prepared artifacts and real inference path.

Dependency PR #111 advances the PR #72 pins to Pydantic 2.14.2 and
pydantic-core 2.50.2 in the main and quality snapshots.
Hash enforcement and dependency security scans are not bypassed.

## Host dependency overrides

The host compatibility jobs use a pinned PM with lock override support. They
pass the tested host's `uv.lock` to each environment that installs exported host
requirements. This preserves the host's security overrides, including
`Pillow==13.0.0`. An export alone does not carry these overrides. PM checks
installed dependencies against that lock and still rejects unrelated conflicts.

## Snyk dependency snapshots

The main-only Snyk job keeps dependency findings and authentication failures
blocking through `snyk test`. Its `monitor` commands do not retry an HTTP 5xx:
the request may have stored the snapshot before the response failed, and a
repeat could add a duplicate history entry. Instead, that specific response is
reported as a warning; other CLI failures still fail the job. The vulnerability
scan remains required even when Snyk's snapshot service is unavailable.

In the **CI** workflow, **Snyk dependency security** checks both the base
and hash-verified optional CPU snapshots. A [completed scan with findings
(exit 1)](https://docs.snyk.io/developer-tools/snyk-cli/commands/test)
still fails its step and job, but no longer prevents the CPU install, pip check
and scan. A base scanner error (exit 2 or 3), a failed CPU install, or
cancellation cannot produce paired evidence. Both scans retain the high
threshold. Monitor steps keep their existing success-only conditions.

After two completed scans, the job retains only `runtime-snyk-evidence-<run_id>-<run_attempt>`
for 14 days. Its `snyk-evidence.json` records the repository, event, ref, commit,
workflow ref and SHA, run and attempt, package version, and each manifest's
SHA-256, exit code, dependency count and sorted list of path digests. Each
digest is SHA-256 of Python's compact ASCII JSON encoding of
`[id, packageName, version, severity, from[1:]]` (separators `,` and `:`).
The project root is omitted; repeated paths are retained. Neither scanner
report is uploaded. Invalid or inconsistent reports fail evidence collection.
The manifest identifies the CLI input. The collector records `target_file_reported`
and `display_target_file_reported` separately. Snyk CLI 1.1309.1 can emit
`targetFile: ""` for pip. Only a matching `displayTargetFile` permits that empty
string, and `target_file_reported` stays false. If a legacy report omits both
fields, both flags are false. A conflicting field always fails collection.
Errors identify the scan and stage without printing report values.

This is diagnostic data only. The required security gate and release gate
still reject a failed dependency job. A dispatch cannot replace a successful
`main` push for the exact release commit.

## Native Hermes installer acceptance

**Hermes native install and upgrade** is a separate GitHub-hosted check on Linux.
It runs for relevant pull requests, pushes to `main`, a weekly schedule and manual
dispatch. The path filters cover the provider, Runtime, extraction, recall,
configuration, credentials, profiles, packaging, installation, dependencies and
native acceptance scripts.

| Lane | Host selection | Result |
| --- | --- | --- |
| `minimum` | Hermes 1.0.1 at `1432f26bd6df5474ce36fb3c77acf4555de283c7` | Blocking |
| `latest-stable` | Latest published stable release from `NousResearch/hermes-agent` | Blocking |
| `latest-main` | Upstream `main`, resolved once per run | Early warning, nonblocking |
| `canary` | Newest published Hermes canary, on the weekly schedule or when requested by manual dispatch | Optional, nonblocking |

`scripts/hermes_native_versions.py` resolves the stable release automatically.
It accepts only published immutable releases with a stable semantic-version tag,
rejects versions older than the reviewed floor 1.1.2, and verifies the tag,
release metadata and ancestry from the minimum host through upstream `main`.
Hermes release tags are currently unsigned; this check relies on the official
repository's immutable GitHub releases and does not claim a cryptographic
signature by a Hermes maintainer. Resolution fails if metadata is missing or
inconsistent; it does not silently substitute an older version. These are CI
test inputs only and do not change published Catalog or package pins.

The resolver job uses its read-only GitHub token only to download public
metadata on the runner. Validation and all Hermes execution take place in a
pinned official Python container, which receives no GitHub token, cache,
runner home or Docker socket. The run summary and retained artifacts record
the Runtime commit, Hermes version and commit, Catalog version and commit, and
each acceptance result. A rerun of failed jobs reuses the successful resolver
job's inputs; rerunning all jobs resolves them again.

Unlike the behavior-contract and wheel-install jobs, this runs the real
`hermes plugins install`, `plugins update`, `plugins doctor` and
`memory status` commands. Fresh installs use the exact candidate commit.
One upgrade starts from the revision currently published in the live Hermes
Plugin Catalog. Two retained upgrades start from Runtime 0.8.0 and 0.7.3.
If the Catalog already names one of those retained revisions, that revision is
tested once. Each case uses a separate disposable profile and advances a private
Git mirror to the candidate before running the normal updater. The original
synthetic profile survives the upgrade, including the retained record ID, a
deletion, and the SQLite Ledger. Independent Hermes provider processes check
the four tools registered with Hermes `MemoryManager`, native prefetch, and a
new write after upgrading. Embeddings come from a loopback fixture. This checks
registration, storage and prefetch, not LLM extraction quality or Qdrant Cloud.

These are custom source installs, not Catalog approvals. If Hermes requires
interactive trust review, the run shows `BLOCKED` and does not pass this
qualification. The check does not disable the scanner or use `--force`.
It is separate from the required security checks and cannot authorize a release.
A red `latest-main` or `canary` native lane writes the repair note into the step
summary and emits a warning annotation. The same maintainer repair path applies:
reproduce the recorded Hermes SHA, then fix plugin compatibility or wait for
upstream and rerun.

The [historical Hermes 0.21.5 run](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/49997705623/job/154116204641)
reported `BLOCKED` for both custom-source install paths. Moving the native
matrix to Hermes 1.0.1 does not change that result, the published Catalog pin,
or standalone MCP compatibility.

## Transient infrastructure retries

The validation workflows have a separate, bounded retry controller. It permits
at most two additional run attempts (three attempts total). It classifies every
failed or capacity-cancelled job before it requests a rerun. Transient failures
use `rerun-failed-jobs`; unacquired capacity cancels use per-job `rerun`, because
`rerun-failed-jobs` does not restart cancelled jobs. Successful matrix jobs are
not replayed.

A failed or capacity-cancelled job qualifies only under one of these evidence
classes:

- `TRANSIENT_BOOTSTRAP`: the job stopped in `Set up job`, and its log shows a
  failed Action archive download plus a strict DNS, timeout or service error.
- `TRANSIENT_NETWORK`: an allowlisted GitHub action step
  (`checkout`, `setup-python`, `upload-artifact` or `download-artifact`) failed,
  every earlier step succeeded, and the log shows a strict transient network or
  service error.
- `UNACQUIRED_RUNNER`: a job concluded `cancelled` with no runner and no steps,
  and its check-run annotation shows GitHub's hosted-runner capacity message.
  The controller restarts those jobs by job id; `rerun-failed-jobs` alone does
  not restart cancelled jobs. Whole-run concurrency cancels (no successful
  sibling job) are rejected.
- `DEPENDENT_GATE`: the aggregate gate failed only to restate a prerequisite.
  It is rerun only with at least one eligible root-cause job.

The classifier fails closed. A test failure, a dependency conflict, a `404`, a
missing credential, a permission error and an unreadable log never qualify.
A `TimeoutError` from Python test code is not network evidence. Quality, lint,
dependency and security jobs are never automatically rerun by this controller,
even when their logs contain a timeout. The Snyk monitor's ambiguous HTTP 5xx
response is handled without resubmitting the snapshot, as documented above. A
run with mixed retryable and non-retryable failures is not rerun.
Fork pull requests, foreign heads, stale events and exhausted budgets are
rejected. A failed controller does not rerun anything and cannot trigger
itself.

The controller reads fresh run and attempt metadata before the request and
again after the classification. It compares the event's attempt and commit SHA
with the live run. Per-attempt concurrency serializes duplicate events. A
successful rerun is recorded separately, so the failed attempt keeps its
original logs and check result.

### Writer timeout diagnostics

`QdrantMemoryProvider.timeout_report()` prints one bounded
`QDANT_WRITER_TIMEOUT` JSON line and returns it. Use it to diagnose a slow or
stalled writer drain. The report holds provider state, worker liveness and
busy state. It also holds queue depth, ledger
status counts, last progress age, recent job durations and a file and function
stack snapshot. It never contains memories, prompts, payloads or credentials. It
takes two samples two seconds apart, so a slow writer is distinguishable from a
stalled one. Counts come from a separate read-only SQLite connection, so the
diagnostics do not compete for the writer lock.

`tests/test_provider.py::test_100_fast_turns_no_loss_and_replay` uses this report
on its 180-second timeout. The specific Windows durability timeout remains
non-retryable. The controller records `TEST_PERFORMANCE_TIMEOUT` and preserves
the evidence. Automatic retry for this test stays deferred until a real run
proves durable progress, no terminal failure and a consistent ledger.

The controller writes a Markdown summary and a JSON artifact for every failure
and every retried run. The record carries the run and commit identity. It lists
each failed job, its category and basis, and each attempt. It records the final
status and any automatic retry. Final statuses are `PASS_FIRST_ATTEMPT`,
`PASS_AFTER_INFRA_RETRY`, `PASS_AFTER_PERFORMANCE_RETRY`,
`PASS_AFTER_UNVERIFIED_RETRY`, `FAIL_NON_RETRYABLE`, `FAIL_RETRY_EXHAUSTED`
and `INCONCLUSIVE`. The audit emits `PASS_FIRST_ATTEMPT` only when it is run
directly for a first-attempt success. The scheduled controller reports failures
and retried runs, so normal first-attempt successes have no audit record.

The controller reads only run metadata and job logs. It never checks out or
executes the triggering head, and it never consumes its artifacts. It reads log
text only to classify a failure.
It fetches its own script through the contents API from the retry workflow's
trusted commit. The fetch permits three download attempts at most. Release and
publish workflows are excluded.

GitHub activates `workflow_run` workflows only after their file exists on the
default branch. Adding this controller in a PR does not activate it before merge.
See [workflow event behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
and [failed-job rerun API](https://docs.github.com/en/rest/actions/workflow-runs#re-run-failed-jobs-from-a-workflow-run).

## Release gate

`publish.yml` requires successful runs of `CI`, `CodeQL`, `Platform compatibility`,
`Standalone compatibility` and `Shared destination security` for the exact
tagged commit on `main`. A missing, failed or still-running workflow blocks the
build before it creates any distribution. A tag can no longer publish a commit
while the Windows matrix is red. The check reads workflow metadata with
`actions: read` and then stops. It does not change Trusted Publishing, OIDC or
environment approvals. A release from an older commit needs green required
workflows for that commit, or a newer commit. The workflow file is read from the
tagged commit. Tag a commit that contains this gate. A tag on an older commit
uses that commit's workflow file and cannot receive this check.

See [standalone CLI and MCP](standalone.md) for the additive host-independent
interface, shared durable core, fixed operator scope and its validation boundary.

Candidate validation must name the plugin SHA and actual test execution. A green
optional Cloud workflow with missing credentials is SKIPPED, not Cloud validation.
Configure the `qdrant-cloud` environment with approved-ref restrictions and
appropriate approval requirements. Manual dispatch can select another ref.
Workflow triggers alone do not protect credentials. Keep credential access
restricted when testing a release.
The compatibility matrix combines an immutable minimum reference, the verified
latest stable release and the moving latest `main`. The weekly tracker adds the host sync-boundary checks.
Merged main `112e403c` passed CI, the platform matrix and executed authenticated
Cloud integration after the finalization PR #18 merged. The earlier `ff5712d`,
`f6a2e97` and `32bd4e7`
snapshots remain in the validation record.
See [validation evidence](validation.md) for exact-SHA run links and the
[release notes](releases/v0.1.0.md) for the published release's support limits.

Ruff lint/format, the Python 3.11 behavior-contract jobs (minimum, latest stable
and latest Hermes `main`), and the separate Snyk dependency and code jobs run
independently. The behavior-contract and host-pin jobs first wait for the shared
Hermes revision resolution. The host contract lanes run files serially because remote tests
restart their disposable server. The minimum Hermes host lane collects
coverage; SonarCloud waits for the test matrix and consumes that artifact, then
waits for its quality gate. The Snyk jobs in `ci.yml` run on pushes to `main` and manual dispatches
targeting `main`; their `monitor` steps run only on pushes. The minimum supported release
v1.0.1 (`1432f26`) and the verified latest stable release are blocking.
The `main` ref moves, and each run records its checked-out SHA in the run summary.
The latest-main behavior and host-pin lanes are nonblocking early warnings.
A red latest-main or canary lane stays visible in the job log, the step summary
and a `::warning::` annotation. `continue-on-error` keeps that failure from
failing the workflow run. `scripts/ci_gate.py` still requires `tests` and
`host-pins` to report success: GitHub maps a failed continue-on-error matrix
leg to success for `needs`, while a minimum or latest-stable failure,
cancellation or skip still fails the aggregate job and the gate. A repository
maintainer owns the repair: inspect the recorded Hermes SHA, reproduce against
that SHA, then land a plugin compatibility fix or wait for an upstream Hermes
fix and rerun. The repository does not auto-file issues for a red early-warning
lane.
A separately pinned PM prepares dependency
environments independently of the host revision under test. Each lane runs a
digest-pinned Qdrant v1.15.5 service and requires REST/gRPC integration,
including restart persistence. The platform contract jobs use the historical
Hermes source fixture `4787e4d`. The Python 3.15 lane imports that fixture for
Runtime API contracts and installs the controlled `qdrant-client==1.20.1` pin
used by the other behavior lanes. It does not qualify Hermes Native on Python 3.15.
Ruff is pinned to 0.15.1 in CI and the local
[pre-commit setup](development.md). Lint includes docstrings and import ordering.
Actions use immutable SHA pins. Both Snyk jobs hold the organization token and
run only on `main` pushes or manual dispatches targeting `main`. Pull requests
and branch pushes verify the dependency inputs with the credential-free
`dependency-lock` job and `Dependency review`
instead. The lock job rejects ranges, remote or VCS sources, option lines,
unpinned entries, unhashed snapshot entries and snapshot drift. Dependency review
fails a pull request that adds a high or critical advisory, or a dependency under
a denied strong-copyleft license. `scheduled-security.yml` repeats the Snyk Code
scan weekly and on maintainer dispatch, so a scan can exist without a push.
The dependency scan is therefore a post-merge gate: a failure on `main` blocks
later work and needs a fix-forward, because the merge already happened. A
repository writer can still edit a workflow that holds a scanner token, because
write access is the GitHub trust boundary. Least-privilege scanner tokens and
protected environments bound that exposure, and the dependency scan no longer
adds a manifest-only path to it.
The credentialed Cloud smoke lane is narrower: it runs only on `main` pushes
(plus manual dispatch). Branch pushes receive repository secrets, so the lane
excludes them.
Fork PRs run
tests without scanner credentials. Their scanner jobs are skipped by conditions.
A missing required token fails a scanner job only when that job is scheduled.
The `Required security scan gate` runs even after workflow cancellation.
It rejects failed, skipped, or cancelled prerequisites.
It requires successful lint, tests, MCP protocol coverage, Codex Windows security,
host pin compatibility, dependency lock, workflow security, secret scanning and,
on pull requests, dependency review. The `tests` and `host-pins` results are
aggregate matrix results: a failed latest-main early-warning leg does not fail
those aggregates, while a minimum or latest-stable failure, cancellation or skip
does. It requires SonarCloud on trusted trees and requires the Snyk jobs on
`main`.
[GitHub permits a merge when a required job skips execution](https://docs.github.com/en/pull-requests/reference/status-checks).
The gate uses `always()` and reads `toJSON(needs)` through `scripts/ci_gate.py`.
It accepts a skip only for a named credential-gated job in the one context that
forbids the credential, and it rejects a successful credentialed scan in an
untrusted context: that would mean the token reached contributor code. A fork
pull request therefore passes with the token-free jobs green and fails on any
skipped test job.

Dependabot pull requests are the one deliberate exception. They run
lint, tests and the platform matrix. Their credentialed
scanner jobs are skipped because Dependabot runs cannot read repository
secrets, and the gate accepts exactly those skips for `dependabot[bot]`. The
credentialed scans run on the resulting push to `main` after merge. Make this
aggregate gate a required branch check. A skipped scanner job alone is not proof
of a successful scan. The gate needs no secrets and executes no PR code.

## Dependency updates (Dependabot)

Dependabot opens grouped weekly version updates for the Python dependencies
and for the GitHub Actions pins (`.github/dependabot.yml`). Every ecosystem uses
a seven-day cooldown, so a freshly published release is not adopted on the day
it appears. Repository-level security updates are enabled as well. Dependabot pull requests run the lint,
test and platform jobs. The credentialed scanner jobs are skipped for
`dependabot[bot]` and re-run on the push to `main` after merge. A dependency
range change also requires the plugin manifest's `python_dependencies` to be
updated in the same pull request. The manifest contract test enforces the
match.

## Code scanning (CodeQL)

A separate CodeQL workflow analyzes the plugin's Python sources and its
GitHub Actions workflows with the `security-extended` query suite. It runs on
pushes to `main`, on pull requests and on a weekly schedule. Results appear
under the repository's Security tab as code-scanning alerts. The workflow
uses immutable action pins and read-only repository permissions, plus
`security-events: write` for the upload. It is independent of the required
security scan gate, runs on its own workflow and consumes no repository
secrets.

## Latest Hermes tracking

`.github/workflows/upstream-compat.yml` runs weekly and through manual dispatch. It
checks out the current Hermes `main` and records the checked-out Hermes SHA and
plugin SHA in the run summary. It then uses the host's canonical test runner for
directory discovery and CLI, setup, checkpoint and session lifecycle, shutdown,
provider and recovery contracts. These tests run on Python 3.11 and 3.14. A
separate direct pytest step checks the host `MemoryManager.sync_all()` admission
and shutdown boundary with `HERMES_QDRANT_REQUIRE_HOST_SYNC=1`. The canonical
runner clears unlisted environment variables, so this required contract runs
outside that runner. The dependency builder remains pinned to the known PM commit
while the tested host source follows `main`. This workflow has read-only repository
permissions, uses no credentials, and adds the `MemoryManager.sync_all()` boundary
checks on top of the latest-main early-warning lane. A green historical run applies only
to the exact Hermes SHA printed in that run summary.

## Separate real-model and Cloud workflows

**Small-model Owner lifecycle smoke** runs weekly and through manual dispatch.
**Optional local embedding** keeps its credential-free provider and setup
contract tests on pull requests and pushes to `main`; its real CPU model
inference steps run only weekly or through manual dispatch. Qdrant Cloud
workflows remain separate and use protected environments restricted by job
conditions to this repository's `main` branch. The native acceptance workflow
uses only synthetic data and a loopback embedding fixture.

## Host pin compatibility

The **Host pin compatibility** job reconciles every host pin with the plugin's
dependency specifiers. It covers each package that the plugin also requires,
including pins in optional extras and dependency groups. It checks the minimum and
the latest host checkouts. It runs under Python 3.11 and records each resolved
host revision in the run summary. It then co-resolves the host pins for
shared packages together with the plugin's optional extras through the pinned
dependency builder. A pin outside the plugin's range, or a resolution that
cannot satisfy both sides, fails the job. This mirrors the dependency manager's
install-time co-resolution of the plugin inside the host workspace. The
required security scan gate includes this job.

## Platform compatibility

`.github/workflows/platform-compat.yml` runs the local behavior and host
lifecycle contracts on Ubuntu 24.04 LTS and Windows with the Python 3.11 baseline;
a representative macOS Python 3.11 job runs on `main` pushes, on manual dispatch
and on pull requests that change OS-specific code. The
Linux-first policy moves the generic Python/SDK matrix to Linux while retaining
native embedded storage, file-locking, Windows SMB/ACL and recovery checks. Like the CI test lane, it installs the reviewed
`qdrant-client` pin from `requirements.txt`, not the newest release in range. The
environment build fails unless `requirements.txt` pins `qdrant-client` exactly once.

## Staged soak workflow

**Soak** (`.github/workflows/soak.yml`) runs from manual dispatch and a weekly
schedule only. It is not a pull request lane, so no contributor change can reach
a cloud credential. The workflow uses two environments: `soak-local` for the
local Qdrant matrix and `soak-cloud` for the optional cloud window. Both allow
`main` only. The local matrix runs six hosted legs (x64 and ARM64, three
scenarios) for eight minutes each. An independent gate must pass before a
five-hour matrix may start. The cloud window keeps the required reviewer, so a
human approves it before it runs. See [soak testing](testing/soak.md) for the
topology, the invariants, the credential contract and the exact dispatch
commands.

## Optional authenticated Cloud smoke

**Optional Qdrant Cloud smoke** runs on pushes to `main` only and supports
manual dispatch after the workflow reaches the default branch. The job uses the
`qdrant-cloud` GitHub Environment. Configure that Environment to allow deployments
from `main` only. The job reads its credentials from that Environment. It creates
only a disposable collection (isolated by a random UUID suffix) and never
passes or prints the values. It writes them to a private temporary file and
removes it at job completion.
Absent URL/key yields an explicit SKIPPED message. This manual lane is outside the
required scan gate. A skip does not establish Cloud compatibility. Its integration
test covers indexes, scope, mutation, migration and reconnection. Deployment restart
remains a Server lane check because Cloud infrastructure is service-owned.

SonarCloud and Snyk use maintainer-managed repository secrets. Contributors do
not need scanner credentials. The `ci.yml` Snyk jobs run only on `main` pushes or
manual dispatches targeting `main`; `scheduled-security.yml` adds a weekly scan
and a manual scan restricted to `main`. High or
critical findings fail the job, and authentication errors also fail.
`requirements.txt` is the PM-exported runtime lock snapshot.

Automated review can require a manual trigger in small repositories. A skipped
review check is not evidence of a completed code review.

Never paste secret values into issues, pull requests or logs. Missing tokens
produce explicit CI failures rather than a misleading green scan. Confirm actual
checks on a pull request before making them required branch protections.


### Shared loopback HTTP review

The opt-in local service has a documented, rule/resource-scoped `python:S5332`
exception in `sonar-project.properties`. Review the [transport decision and its
expiry conditions](shared-memory/architecture.md#reviewed-local-http-transport-decision-sonar-s5332)
with the shared-service PR. This does not change the quality thresholds or exempt
other security analysis. Remove the exception before introducing a remote listener and complete a new
transport and authorization review.

## Workflow security and secret scanning

`Workflow security analysis` and `Secret scan` run on every push and pull
request. `Dependency review` runs on pull requests, including forks. All three
are credential-free, so these checks can safely process untrusted pull requests.

- `Workflow security analysis` runs actionlint 1.7.12 and zizmor 1.32.0 over
  `.github/`. zizmor fails on any finding. `.github/zizmor.yml` holds three
  reviewed, file-scoped exceptions: the `workflow_run` retry controller, the
  pinned global CLI in the Codex cloud probe, and the `./` reusable-workflow
  form. Rules are never disabled globally.
- `Secret scan` runs gitleaks 8.30.1 over the commits that the event
  introduced. It prints findings with `--redact`, so a value never reaches a
  log, and it writes no artifact. The root `.gitleaksignore` contains exact
  fingerprints for the two audited synthetic test fixtures; other findings
  remain blocking. A synthetic fixture that trips a new rule gets an
  inline `gitleaks:allow` comment with a reason; a scan report is never
  committed, because it carries commit metadata. Full-history detection stays
  with GitHub secret scanning and push protection, which need no workflow and
  are enabled on this repository.
- `Dependency review` runs on pull requests, fails on high or critical
  advisories, and denies AGPL-3.0, GPL-2.0, GPL-3.0 and SSPL-1.0 licenses. It
  reads the dependency graph that GitHub maintains for the repository.

Both binaries are downloaded from a GitHub release over HTTPS and verified
against a committed SHA-256 before use. The zizmor action is pinned to a full
commit SHA and to an exact zizmor version.

`scheduled-security.yml` repeats the Snyk Code scan weekly and on maintainer
dispatch. That is the only credentialed scan outside a `main` push, and no pull
request can trigger it.

`scorecard.yml` publishes an OpenSSF Scorecard result weekly, on `main` pushes,
and on manual dispatches targeting `main`. A dispatch from another ref skips
the job. It uses a read-only `GITHUB_TOKEN` and requests OIDC only to publish
the score. It never gates a pull request, and no long-lived token is created.

Free-tier limits, trigger counts and the settings that only the maintainer can
change are recorded in [CI free-tier policy](ci-free-tier-policy.md). The
current risk register and trust boundaries are in
[CI security audit](ci-security-audit.md).

## Linux-first native platform qualification

Hosted macOS capacity is scarce, so macOS runs only where it can find something
that Linux and Windows cannot.

| macOS job | Pull request | Push to `main` | Weekly and manual |
| --- | --- | --- | --- |
| `Local contracts` (Python 3.11, full local suite) | Only for OS-specific code | Yes | Manual only |
| `Standalone CLI and MCP` (Python 3.15, SDK 2.x) | No | No | Yes |
| `CPU model` (real ARM64 inference) | No | No | Yes |

- `platform-compat.yml` starts a small Linux `scope` job. It reads
  `.github/scripts/ci_platform_scope.py` from the trusted pull-request base
  commit. The policy lists the modules that use file or database locks, process
  signals, socket reuse, POSIX ownership and permissions, anchored paths or
  macOS branches, plus the policy and its workflow. An unreadable base policy, a failed diff or an empty change set
  requests macOS. A pull request therefore cannot edit the policy and skip the
  check in the same change.
- Other changes, including dependency updates and new files, do not start macOS
  on a pull request. The `main` push runs the full local suite on macOS, so a
  regression there appears after the merge. `publish.yml` still requires that
  exact-commit `Platform compatibility` run before a release. Several quick
  merges cancel the older runs, so only the newest commit is sure to get one.
- `tests/test_ci_platform_scope.py` fails when a Runtime module starts using one
  of these primitives without being listed in the policy.
- `Standalone compatibility` and `Optional local embedding` start their macOS
  jobs weekly and on manual dispatch. A push to `main` does not cancel those
  runs. Before a release that changes the optional
  CPU dependencies, dispatch `Optional local embedding`: no push checks their
  macOS wheels.
- Linux and Windows matrices are unconditional and unchanged. macOS jobs are not
  required branch checks. GitHub reports an omitted job as skipped, not passed.
- Feature-branch pushes do not start a second lane beside the pull request
  (`push` is `main` only).
- The jobs stay on Apple Silicon. Current `cryptography` and `onnxruntime`
  releases have no Intel macOS wheels; see
  [macOS runner architecture](python-315.md#macos-runner-architecture).

The 30-day GitHub Actions sample (latest 5 runs per selected workflow) found
that macOS queue time dominated workflow wall time (median ~215–1039 s,
p95 up to ~2362 s depending on workflow), while actual macOS execution was
much shorter (median ~19–439 s). See
[`docs/validation/python-315/ci-audit-30d-summary.json`](validation/python-315/ci-audit-30d-summary.json)
and [`docs/python-315.md`](python-315.md) for the sample and Python 3.15
qualification evidence.
