# Validation and compatibility

This page records reproducible checks and the revisions to which they apply.
For installation, see the [README](../README.md). For supported deployment
boundaries, see [security](security.md) and [standalone setup](standalone.md).
A passing result for one revision does not certify later changes, every agent
model, or a production deployment.

See [retrieval metric definitions](validation/retrieval-metrics.md) for
denominators, cutoffs, incomplete evidence and the October 6 pilot fixture.

The [2026-12-07 Grok Build VM baseline](validation/p0-real-model-baseline-2026-12-07.md)
covers the full set of VM measurements. The
[2026-12-08 Mac mini follow-up](validation/p0-real-model-baseline-2026-12-08-mac/README.md)
covers the six synthetic Hermes 64k tools-without-skill scenarios.
The [hardened Hermes and recall follow-up](validation/p0-hermes-hardened-2026-12-08/README.md)
records the later six-scenario run and a focused-query comparison on the same Mac.
These packs are archived synthetic evidence with original tested SHAs and
limitations. They are not current production acceptance certificates. The
single successful hardened Mac run must not be read as general production
readiness. Digests, pack classification, known limitations, and reproduction
notes are in the
[December 2026 archive manifest](validation/p0-baseline-archive-manifest-2026-12.json).

## Published Runtime 0.8.1 (2026-12-20)

[Runtime 0.8.1](https://github.com/cnkang/hermes-plugin-qdrant-memory/releases/tag/v0.8.1)
was published from commit `7d015a3892fa865d9c0e22700c8576e9575681c3`.

- [Native Hermes installation and upgrade](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/50613426100)
  passed fresh installation and upgrade from 0.7.3 on Hermes 1.0.1 and Hermes
  `main` at `686a443`. This workflow uses a loopback embedding fixture; it does
  not measure live-model extraction quality.
- [Authenticated Qdrant Cloud](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/50613419479)
  passed one integration test. The scoped Cloud Owner devices and recovery job
  was skipped.

Hermes 1.1.1 became the latest stable host release on 2026-12-24, after Runtime
0.8.1. The Runtime 0.8.1 release evidence above does not include a separate
Hermes 1.1.1 acceptance run. See [distribution versions](distribution-versions.md)
for the channels and versions checked on 2026-12-27.

The dated records below preserve their original results. A section titled
"candidate checks" describes tests performed before that version was published;
it does not mean the version is still unpublished.

## Unreleased development `main` evaluations

- [Phase 7 validation summary](validation/phase7-validation-summary.md):
  frozen baseline `0c4571e` (initial post-SonarCloud `main`: `7d56992`; latest
  evaluated unreleased `main`: `8be54da`), separating deterministic fixture vs
  real Ollama (`qwen3-embedding:4b` dim=2560 + `qwen3:4b-instruct`), embedded vs
  Docker Qdrant `v1.20.1`, v1 vs v2 scoring, and post-baseline updates: PR `#267`
  (`f85a5a7`) fixed all 5 `F-combined` regressions (`NC035/036/037/038/040`) and
  isolated `NC108` `startup_probe`; PRs `#268` (`441b220`) and `#270` (`8be54da`)
  cleared live SonarCloud `OPEN` + `CONFIRMED` (`159 → 0`) and Snyk Code
  (`0 HIGH`); GitHub Actions `cloud-smoke.yml`, `owner-model-quality.yml`, and
  `natural-eval-cloud.yml` (Qdrant Cloud `57/57`) passed, while the OpenRouter
  31B natural-conversation job timed out on `C-default-NC036` and
  `deepseek-v4.1-flash:cloud` remains unverified.
- [Phase 4 recall root-cause analysis](validation/phase4-recall-root-cause-analysis.md):
  plugin-side A/B/C=0 revocation guarantee vs Hermes host D/E boundary, plus
  the verified upstream Hermes PR `#155772` comparison (`NC094`/`NC095a`/`NC095b`)
  and Issue `#169251` architectural reference.

These records cover unreleased `main` and experimental default-OFF features;
they are not production accuracy claims or a `0.9.0` release.

## Memory policy evaluation (2026-11-26)

Local measurements on labeled synthetic datasets. The harness now reports
nearest-rank p50/p95 instead of the maximum sample, separates execution health
from quality, and excludes provider failures from every denominator.

- Admission, v1 historical set and v2 development set, `qwen3:8b`: v1 precision
  0.90, recall 0.93, false-memory rate 0.15. v2 precision 0.83, recall 0.97,
  false-memory rate 0.28. A held-out set authored before the candidate prompt
  gives 0.72 precision and a 0.50 false-memory rate for the shipped instruction.
- Candidate instruction (isolated, not shipped): held-out precision 0.93 and
  false-memory rate 0.10, but development precision 0.70. It misses two
  acceptance targets and stays EXPERIMENTAL.
- Retrieval: 14-memory fixture Recall@5 1.00, MRR 0.94. A 360-memory hard-negative
  fixture gives Recall@5 0.97 and MRR 0.92, with per-slice Recall@1 of 0.86
  English, 0.96 Chinese and 0.86 mixed.
- Real-Hermes Skill A/B, 28 scenarios per arm, explicit MCP tools only: the
  rewritten description raised Skill selection from 4 to 9 runs, while passed
  expectations stayed at 13 per arm. No task-quality improvement was measured.
- Deterministic checks: `tests/test_quality_policy_dataset.py`,
  `tests/test_retrieval_multilingual_fixture.py` and
  `tests/test_retrieval_scale_fixture.py`.
- Full record, failure examples, limitations and reproduction steps:
  [memory policy evaluation](validation/memory-policy-evaluation-2026-11.md).
- These numbers describe one local extraction model and one free router model on
  synthetic text. They do not establish production accuracy or a user experience
  improvement.

## Runtime 0.7.3 candidate checks (2026-11-23)

Local validation of the coordinated release candidate in its release worktree:

- On Python 3.14, the targeted recovery, release contract, README, manifest and
  install-guide suites passed: 114 passed, 1 deselected. The Hermes manifest
  parser test was deselected because the isolated environment does not include
  the Hermes host package; the host compatibility CI remains required.
- The recovery suite includes a write to an existing point ID that keeps the
  collection count unchanged. It confirms the saved plan becomes stale and
  resume refuses to reuse the old recovery point.
- The repository's standalone acceptance suite passed against both locally
  built artifacts in isolated Python 3.14 installs: 353 passed from the wheel
  and 353 passed after reinstalling the sdist.
- `uv lock --check`, Ruff lint, Ruff format check (201 files), wheel/sdist build
  and `twine check --strict` passed.
- These checks apply to the local candidate tree. PyPI installation, release
  provenance, protected Runtime CI gates, cross-platform compatibility, Hermes
  host integration and authenticated Cloud behavior are not established here.
  They require the reviewed PR and, for publication checks, the public 0.7.3
  artifact.

## Runtime 0.7.1 candidate checks (2026-11-15)

Local validation for the upgrade-recovery and Shared Owner receipt fixes:

- Python 3.14.7 on macOS arm64: 1,534 passed, 52 environment-gated skips, 0
  failed across 110 test files. The run was serial (289 s) against the current
  Hermes `main` checkout and a real Qdrant Server container at the reviewed
  1.20.1 digest.
- Ruff lint and Ruff format check passed across 198 files. The Markdown link
  check passed for 99 files with no missing local links.
- Regression tests use real on-disk embedded stores and SQLite ledgers. They
  cover a crash after the backup copy exists but before its step record, and reject a partial backup without a completion marker. They
  cover a replan that must not replace that record, resume reuse of the
  existing recovery point, and repeated resume without a second backup. They
  also prove that a repeated resume does not add a policy generation.
- Further cases cover a plan replaced while the writer lease is acquired, a
  receipt present before plan, a receipt that appears after plan, and a receipt
  seen again at resume. They also cover recovery that reopens the same plan and
  a terminal-event receipt that must not block.
- Published MCP 0.3.3 / Runtime 0.6.2 to candidate 0.7.1 wheel: the old MCP
  distribution wrote a sanitized embedded profile in one virtual environment.
  A separate environment installed only the candidate wheel and ran `upgrade
  plan`, `apply` and `status`.
- The artifact run kept both original point IDs, payloads, scope and embedding
  fingerprint. It kept the deleted memory absent from the collection and the
  recovery point, accepted a new write, and reported one policy generation.
  The repeated apply returned `already_applied`. This runs locally and in the
  packaging CI job.
- Native Hermes upgrade: a temporary profile installed the Catalog 0.6.3 entry
  at `b8c1d8ba` and used local Ollama `qwen3-embedding:4b`. It upgraded to the
  candidate commit `b2c0df1` through an immutable `--ref`. The provider was
  listed before and after the upgrade.
- After a fresh process, the original point IDs were present and the deleted
  memory was absent. A new write was visible, and `queue_prefetch` plus
  `prefetch` returned the old and new memories. Dependency preparation used
  `--no-deps` because the shared PM workspace rejected duplicate plugin member
  names. The host environment already contained the declared dependencies.
  This run validates provider and storage behavior, not PM dependency
  installation.
- The existing public 0.6.1 and 0.6.3 to wheel packaging checks remain in the
  same workflow and passed on the candidate commit.

Packaging run: https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/43671470086
- Public PyPI wheel revalidation: after `v0.7.1` was visible, a fresh
  environment installed `hermes-plugin-qdrant-memory[mcp]==0.7.1` from PyPI.
  It upgraded the same published MCP 0.3.3 / Runtime 0.6.2 profile and kept the
  original IDs, payloads, scope and fingerprint. The deleted memory stayed
  absent, a new write was visible, and `pip check` passed.

- Boundary guard on this branch: the same real embedded fixture now records a
  committed Ledger watermark in the plan. A no-write resume reuses the original
  backup; an in-place Runtime update makes `status` report `plan_stale_reason:
  write_since_plan` and `resume` refuse with `upgrade plan --replace`. A failed
  operation that never committed does not advance the watermark, but it remains
  an unresolved-work blocker. The isolated suite is 1,541 passed, 52 skipped,
  including 52 upgrade-policy tests.

- Write-boundary probe against the public PyPI 0.7.1 wheel
  (`0cbb7ed46dbe1eac191e51e076601c2744dc21dd108db03bf17e357b60aea75a`):
  an isolated embedded profile planned, paused after the verified backup, then
  updated one existing memory through the Runtime operation path. The point
  count and ID stayed unchanged. `status` reported `plan_stale: false` and
  `next: upgrade apply`; `resume` returned `ready` and reused the pre-write
  backup. This records the published gap, not a passing guard.

The 52 skips are the same environment gates as earlier releases. They cover
authenticated Cloud, a prepared local model cache, Windows-only paths, the Pi
quality driver and the shared-security device server. The full CI matrix is
recorded on the release pull request.

## Clean Hermes PM acceptance (2026-11-16)

This run used an independent Hermes checkout and a new Python environment; it
did not reuse the active Hermes profile or its dependency environment.

- Hermes: `v0.23.1+7594.g8783054`, commit
  `8783054ef6cbafd86f10892241436862c1171a66`, from a detached worktree
  (`<scratch>/hermes-pm-clean`).
- Base environment: a new Python 3.14.9 virtual environment with no
  `qdrant_client` and no `fastembed` before installation.
- Temporary `HERMES_HOME`: a new `profiles/default` directory. The Hermes PM
  environment was created under the isolated install store, not by extending
  the active Hermes environment.
- Catalog install: `hermes plugins install qdrant-memory` installed the
  Catalog `community@b8c1d8ba` source at Runtime `0.6.3`.
- Upgrade entry: the supported source-install path
  `hermes plugins install https://github.com/cnkang/hermes-plugin-qdrant-memory
  --ref cc5cac025f5d18afb5c698b2b5db444e30fc240e --force --yes-deps` installed
  Runtime `0.7.1`. The literal `plugins update` command was not used because it
  has no `--ref` option and the Catalog pin remains `0.6.3`.
- Dependency resolution ran without `--no-deps`. The PM environment resolved
  `qdrant-client 1.20.0`, `httpx 0.28.1`, `portalocker 3.2.0`,
  `jsonschema 4.26.0` and `uvicorn 0.54.0`.
- Data: three synthetic records were written through the four scoped provider
  tools on the 0.6.3 install. Their IDs, scope `uid:501 / hermes` and
  fingerprint `8b5dffffa9f5477f8d0727a7b6b50e4b755e665a3ccb6ef0b500af46614a6b91`
  survived the update. After restart, the four tools remained available; the
  deleted record did not return, a new record was visible, and `prefetch`
  returned the old and new records without the deleted one.
- Remaining gap: the plugin manifest declares `mcp>=1.30,<3`, but the PM
  environment did not install the `mcp` distribution, including after
  `hermes pm repair`; `mcp` is therefore `MISSING` while the four native
  provider tools work. The optional MCP-server entry point is not validated by
  this run. The `pywin32` warning is a platform conditional on macOS and is not
  a macOS failure.

This is local acceptance of the published `0.7.1` source and the PM
source-install path. It does not change the Catalog pin and is not an upstream
repin request.

## Runtime 0.7.0 candidate checks (2026-11-14)

Local validation for the policy upgrade release:

- Python 3.14.7 on macOS arm64: 1,508 passed, 52 environment-gated skips, 0
  failed across 110 test files, run serially (281 s) against the current Hermes
  `main` checkout and a real Qdrant Server container at the reviewed 1.20.1
  digest.
- Ruff lint and Ruff format check passed across the repository.
- Markdown link check passed for 95 files with no missing local links.
- Qdrant patch upgrade rehearsal: one volume moved from the 1.20.0 image to the
  1.20.1 image and back through a copy restore. Points, payloads, vectors and
  payload indexes were identical before, after and after restore.
- The embedded adoption tests open a real on-disk store, close it, upgrade it,
  and compare every point with a destination initialized directly at the target
  version. Interruption tests cover a crash after a step succeeded but before
  its record was written.
- Published-wheel upgrades in isolated environments: public 0.6.1 and public
  0.6.3 profiles kept their Qdrant point, ledger event, shared credential and
  profile sentinel after installing the built 0.7.0 wheel. Both runs reported
  `verify` PASS with one stored record.

The 52 skips are the same environment gates as earlier releases: authenticated
Cloud, a prepared local model cache, Windows-only paths, the Pi quality driver
and the shared-security device server. GitHub's minimum/latest Hermes matrix,
the Linux/macOS/Windows contracts and the security jobs run on the release
commit and are recorded in the release pull request.

## Runtime 0.5.4 pre-release candidate checks (2026-11-02)

Local validation for the maintainability release:

- Python 3.14.7: 1,227 passed, 14 environment-gated skips, 0 failed. The isolated
  test environment used the current Hermes `main` checkout.
- Ruff lint and Ruff format check passed across the repository.
- SonarCloud reports zero open issues for the pull request that carries this
  release, including the maintainability rules that the refactor targets.
- The public Python API is unchanged. An AST comparison against the previous
  release found no removed or re-signed module-level function or method.
- The test inventory holds 693 test functions before and after, and the
  assertion count grows from 2,630 to 2,694 because composite assertions were
  split.

The same environment-gated skips as 0.5.3 remain. They require prepared local
model caches, authenticated Cloud or live shared-security deployments, and a
device-server URL in the full-suite lane. Some also need an optional relation
model or a separate Pi adapter checkout. GitHub's minimum/latest Hermes matrix,
Linux/macOS/Windows contracts, CodeQL and the dependency/security jobs run on
the release commit and are recorded in the release pull request.

## Staged soak system (2026-10-30)

The [soak harness and workflow](testing/soak.md) landed with the two GitHub
environments that hold its configuration. A local quick-profile window passed on
ARM64 for the `steady`, `restart` and `network` scenarios, and the harness
contract tests and the full repository suite passed. GitHub-hosted quick mode is
BLOCKED until the workflow reaches `main`, because both environments allow only
`main`. The [record](validation/soak-quick-mode-2026-10.md) lists the measured
windows, the environment audit and the items that were not run.

## Runtime 0.5.3 pre-release candidate checks (2026-11-01)

Local validation for the provider initialization lifecycle fix:

- Python 3.11.15: 1,227 passed, 14 environment-gated skips, 0 failed. The
  isolated test environment used the current Hermes main checkout and
  `python-dotenv==1.2.4` from its declared dependencies.
- Python 3.14.0: 1,227 passed, 14 environment-gated skips, 0 failed.
- The full runs emitted one and two warnings respectively from Qdrant's embedded
  local mode about server-only payload indexes/search parameters. No test failed.
- A disposable `qdrant/qdrant` Server pinned to
  `sha256:0fb8897412abc81d1c0430a899b9a81eb8328aa634e7242d1bc804c1fe8fe863`
  passed the HTTP/gRPC remote contract and real WriterLease contention/recovery
  lane (3 passed, 1 not selected), and the device-server security tests
  (2 passed). It used isolated loopback ports and no persistent volume.
- Ruff lint, Ruff format check and `git diff --check` passed.

The skipped tests require prepared local model caches, authenticated Cloud or
live shared-security deployments, and a device-server URL in the full-suite lane.
Some also need an optional relation model or a separate Pi adapter checkout. They are not claimed
as verified here. At this pre-release checkpoint, GitHub's minimum/latest Hermes
matrix, Linux/macOS/Windows contracts, CodeQL, dependency/security jobs,
packaging and published-artifact installation were still pending. The following
section records the later release and public-package verification. No production
collection or user memory was accessed.

## Runtime 0.5.3 published package verification (2026-11-01)

The release gates completed successfully for [PR #105](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/105), and the immutable `v0.5.3` tag is published as [Runtime 0.5.3](https://github.com/cnkang/hermes-plugin-qdrant-memory/releases/tag/v0.5.3). The [publish workflow](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/41294701784) built and tested the wheel and sdist, published through PyPI Trusted Publishing with attestations, and verified the public artifacts.

Post-publication checks used a fresh Python 3.15 virtual environment and installed `hermes-plugin-qdrant-memory[mcp]==0.5.3` from public PyPI. The downloaded wheel and sdist SHA256 values matched PyPI's file metadata, `pip check` passed, and both CLI help commands worked. Tests exercised the installed package rather than importing the checkout:

- The WriterBusy lifecycle regression passed, including failed initialization, safe callbacks and tool errors, explicit retry, and a subsequent memory write/read.
- The real cross-process WriterLease contention and recovery regression passed using the installed package in the child process.
- The official MCP stdio SDK test passed with MCP SDK 2.3.0. `tools/list` returned the four existing tools and an isolated write/read request succeeded.

These checks did not access a production collection or user memory. The post-publication run verifies the public Python package and isolated local
behavior. It does not claim live Cloud, shared-security deployment, Pi adapter
support, or all operating-system coverage beyond the linked CI matrices.

## Runtime 0.5.2 checks (2026-10-29)

Release checks on the 0.5.2 head passed:

- Full local suite with a real Qdrant container: 95 files, 1142 passed, 0 failed
  and 11 gated skips.
- The [restart-boundary record](validation/restart-boundary-retry-2026-10.md)
  lists the fault-injection evidence and the checks that were not run.
- The remote client suite passed again with MCP SDK 2.3.0 and httpx2.
- [Publish workflow](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/40818055236)
  built the wheel and the source archive, tested both installed forms, and
  published to PyPI with provenance.

The 0.5.2 patch changes no schema, collection identity, credential format or
tool schema. Limits recorded for 0.5.0 still apply.

## Runtime 0.5.1 checks (2026-10-24)

Release-preparation checks on the 0.5.1 head passed:

- Full local suite with a real Qdrant container: 90 files, 1076 passed, 0 failed
  and 11 gated skips.
- The two-device acceptance run with OpenCode and Pi. The
  [cross-device record](validation/cross-device-opencode-pi-2026-10.md) lists the
  matrix, three fixed defects and two open limits.
- Release CI tests the installed wheel and the source archive before publication.

The 0.5.1 patch changes no schema, collection identity or credential format.
Limits recorded for 0.5.0 still apply.

## Runtime 0.3.0 checks (2026-10-16)

Release-preparation checks on the preparation head
([PR #53](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/53)) passed:

- Local: 44 files, 442 tests passed, 0 failed, 4 skipped (behavior contract
  suite).
- [Behavior/security CI](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38763388693),
  [Platform compatibility](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38763388746),
  [Standalone acceptance](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38763388459),
  [Optional CPU embedding](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38763388706),
  [Runtime packaging](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38763388870)
  and [CodeQL](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38763388632).
- The optional CPU embedding job prepares the pinned model artifacts and runs
  the real offline model acceptance on Linux, macOS and Windows with Python
  3.11.

## Runtime 0.2.1 checks (2026-10-13)

Behavioral checks on revision `b7b42799f29ee3ba83b91aa4f7cec3b30cc4dd21` in
[PR #37](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/37) passed:

- Local Python 3.14.7: 355 tests with minimum Hermes v0.21.5
  (`f97608f178d1ffeca59860195ab7da295f7c8e5f`) and 355 with latest main
  (`63d0b94120027d487c9a5235b9ec64b696af1b26`), zero skips. Local vectors and
  LLM responses are deterministic fixtures, not live model certification.
- Fresh Python 3.11.15 wheel and Python 3.14.0 sdist: 30 standalone tests each,
  zero skips, real installed CLI/public API/official stdio MCP, no Hermes.
- [Behavior/security CI](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38363304389):
  minimum/latest Hermes × Python 3.11/3.14, 357 passing tests and one secret-gated
  Cloud skip per lane. Disposable Docker Qdrant HTTP/gRPC Server contracts ran.
- [Three-platform contracts](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38363172850),
  [standalone matrix](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38363172820),
  [wheel/sdist packaging](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38363304369)
  and [CodeQL](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38363304404).

The new regressions first failed on all three no-LLM entrypoints before the
fix. Explicit writes retain distinct texts at cosine 0.92, 0.97 and 1.0. Exact
canonical duplicates skip only within scope. Automatic factual relations pass.
Schema/IDs/ledger/migration code remains unchanged. No personal data or paid LLM
was used. Local Docker was unavailable, and Cloud was not executed for these checks.
Later documentation commits require their own current CI checks. Public PyPI
0.2.1 installation and catalog upgrade acceptance run in separate release steps.

## Source-preview validation (2026-10-12)

The following sections are historical evidence for their stated revisions.
Runtime 0.2.0 subsequently published standalone CLI/MCP on PyPI. The 0.2.1
release adds explicit-write regressions in `tests/test_explicit_dedupe.py` and
`tests/standalone/test_explicit_writes.py`. Run the current CI and package
acceptance before certifying a revision. See [0.2.1 notes](releases/0.2.1.md).

Runtime revision `2f4150bd14fa004f84511ad534b189e088c694b8`, submitted in
[PR #35](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/35), includes
durable transcript-author isolation and the standalone CLI/MCP interfaces.
These interfaces are a source preview. They are not included in the published
v0.1.0 release or its Hermes catalog pin.

| Check | Verified boundary | Public result |
| --- | --- | --- |
| Backend CI | Minimum supported Hermes and latest upstream `main`, Python 3.11/3.14, behavior contracts, disposable Qdrant Server, Ruff, Snyk and SonarCloud | [CI run](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38264152648) |
| Platform compatibility | Linux/macOS/Windows × Python 3.11/3.14, embedded storage and Hermes lifecycle | [Platform run](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38264152705) |
| Standalone CLI/MCP | Installed JSON CLI, public API and official MCP protocol contracts without Hermes, across the same OS/Python matrix | [Standalone run](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38264152730) |
| Code scanning | Python and GitHub Actions CodeQL | [CodeQL run](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38264152715) |
| Companion skill | Package distribution, Hermes E2E, Pi loading, standalone CLI/MCP and fresh runtime installation | [Skills run](https://github.com/cnkang/skills/actions/runs/38264236539) |

The local backend suite passed 342 tests using an isolated profile and
deterministic embedding/LLM fixtures. Regression coverage includes mixed authors,
restarts, branch/reset transitions and failed author-record writes. A fresh
`npx skills@1.7.0` installation from GitHub at skills revision
`acbce68b925a8f735986d15b15fb701099533a16` installed this backend revision.
It verified package provenance. It passed CLI initialization/diagnostics/write
and official MCP discovery/search/delete.

These tests do not use personal memory collections or paid model calls. The
fresh installation test uses localhost embeddings. CLI/MCP scope sharing is
tested with sequential clients. It does not establish concurrent-writer support.
See the [MCP compatibility guide](mcp.md#evidence-and-limits) for agent-specific
registration, discovery and tool-call boundaries.

## Initial standalone snapshot (2026-10-12)

The initial standalone implementation in
[PR #33](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/33) merged as
`8fd42572738b15a1abcad62aeecd0de9b1877e3a`. The initially reviewed head of the
subsequent [documentation PR #34](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/34),
`efe1c943e01c9f22213908365a01d4a8711d47e2`, is its direct child. That update
changed only documentation and `CHANGELOG.md`: standalone runtime sources were
unchanged, while the complete trees differed.

That implementation passed 326 local backend tests and 27 standalone contracts
in a fresh Python 3.11 wheel installation. Recorded CI results include
[backend CI](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38225834759),
[standalone compatibility](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38225834720),
[platform compatibility](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38225834663)
and [CodeQL](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38225834614).
Local acceptance used Codex CLI 0.160.0, OpenCode 2.0.24 and Pi 1.1.0 with
disposable profiles. These results establish the documented interface boundaries,
not unrestricted live-model compatibility.

## Cross-device OpenCode and Pi acceptance (2026-10-23)

Two physical devices, three agent instances (OpenCode on each device and Pi on the
second) shared one protected Owner over verified HTTPS. The run exercised basic
sharing, update, delete, compare-and-swap, concurrency and authorization
isolation. It also exercised Pi lifecycle capture and recall, restart, crash,
outage replay and backup restore, with real agent processes. The run found three Runtime defects, all
fixed here, and two open design limits. See the
[cross-device acceptance record](validation/cross-device-opencode-pi-2026-10.md)
for the matrix, evidence and limits.

## Hermes catalog installation (2026-10-11)

The official Hermes Plugin Catalog pin
`5ec9cac094e5e9dc80e1cd25b241bcec44019d5b` was tested on a fresh profile with
embedded Qdrant and local Ollama. Discovery, installation by catalog name,
dependency preparation, provider registration, initialization, real memory
writes, cross-session recall, restart recovery, update/delete, inventory/export
and scoped deletion passed. See the
[catalog acceptance record](validation/catalog-integration-acceptance.md) for
versions, provider limitations and reproduction steps.

That record was merged in [PR #31](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/31)
at `1f58b8534df7eb94d2385bfceb6927b850545031`, with passing
[CI](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38112568943),
[platform compatibility](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38112568962)
and [authenticated Cloud smoke](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/38112568954).
Catalog installation uses its own immutable pin. Newer default-branch
documentation and source-preview features do not change that pinned version.

## Published release and live acceptance

The [v0.1.0 release notes](releases/v0.1.0.md) describe the Hermes technical
preview and its support limits. Recorded release validation includes
[CI](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/37896752887),
[six OS/Python jobs](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/37896752957)
and [authenticated Cloud integration](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/37896752899)
at `112e403c414f90905325322bab135493a0b03b85`. Post-release scoped-deletion
validation also passed
[CI](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/37943322913),
[platform compatibility](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/37943322889)
and [Cloud integration](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/37943322869).

A live Quick Start on 2026-10-09 used a fresh macOS arm64 profile and local Ollama
embeddings. It passed installation, conversation extraction, cross-session
recall, update/delete and restart verification. Slow local chat models exceeded
the default auxiliary-call timeout. The [configuration guide](configuration.md)
documents the LLM output budget and the embedding timeouts. The
[operations guide](operations.md) documents retry and recovery. This was one
deployment, not a production capacity benchmark.

## Reproducing checks and interpreting results

Use [development setup](development.md) for the host runner, isolated dependency
environments, lint and local tests, and [CI services](ci.md) for required matrices
and scanner configuration. Each latest-Hermes job records its actual upstream
SHA because upstream `main` can change between runs.

Authenticated Cloud smoke is optional and explicitly skips when credentials are
absent. Such a skip does not validate Cloud behavior. Test execution, not
configuration alone, establishes the reported boundary.

Retrieval and recovery measurements are separate synthetic checks. See the
[retrieval baseline](retrieval-baseline.json) and
[recovery benchmark](recovery-benchmark.md) for fixture sizes, measured revisions
and limitations. They do not establish production retrieval quality or capacity.

### Free OpenRouter case budget

The [default NC035 probe](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/53125435400/job/164509906538)
started another chat request at 296.819 seconds, just before its 300-second
deadline. The development runner now allows 450 seconds per OpenRouter case
in every arm and reports that budget in the summary. The 90-second request,
60-second drain, retry limits, zero-price policy and 45-minute job limit
remain in force. Qdrant Cloud fixture cases retain 300 seconds. Timeouts
remain failures and do not yield quality scores.
