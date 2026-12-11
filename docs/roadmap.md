# Road to 1.0

This proposal identifies evidence the maintainers can review before committing to stable public contracts. Workstreams below identify responsible roles. They do not assign people or promise dates.

## Milestones and dependencies

| Stage | Available evidence | Next decision and dependency |
| --- | --- | --- |
| Released Runtime 0.7.3 | [Release notes](releases/0.7.3.md) describe verified embedded recovery points, plan watermarks, supported volumes and handoff limits. | Runtime maintenance assesses scoped fixes, dependency advisories and compatibility for each exact candidate. MCP, Catalog and Skills have independent distribution lifecycles. |
| Merged development | [Runtime main snapshot](https://github.com/cnkang/hermes-plugin-qdrant-memory/tree/13e9f479389251dae2dde8267ee887868fc343a0) includes oversized lifecycle candidate handling. | Establish a reproducible baseline against both main and the released tag before promoting development claims. |
| Candidate 0.x work | The [decision index](validation/experiment-decisions.md) tracks whole-record packing, admission, final-answer and lesson studies with original PRs. | Context work needs host-specific framing and authorization tests. Quality work needs independent frozen fixtures, corrected grading and complete paired runs. |
| Possible 0.8 | Lessons have an evidence contract under study. Multi-session effectiveness, trustworthy host provenance and production admission remain open questions. | Review coherent measured user benefit, security gates and rollback first. Keep learning experimental until independent evidence supports admission. |
| Proposed 1.0 candidate | Existing contracts, operational guidance and tests supply individual pieces of evidence. | Agree the supported host/deployment matrix, run it on a release candidate and obtain independent acceptance. Releasing requires a separate maintainer decision. |

During 0.x, maintainers may retire an experiment or change an interface. Explain compatibility, rollback and data migration before changing a supported surface. Existing collections and fingerprints require explicit operator action. For 1.0, document supported data, configuration and tool contracts, announce deprecations with a migration path, and test old data against candidate releases. Any fixed support duration needs maintainer agreement.

## Proposed readiness matrix

Status describes the full criterion on an independent 1.0 candidate. **UNKNOWN** means evidence is incomplete. **FAIL** requires a demonstrated miss, **PASS** requires recorded acceptance, and **NOT APPLICABLE** needs a scoped rationale. For quality and resource budgets, measure representative baselines first, then freeze numeric thresholds before candidate runs.

| Dimension | Acceptance criterion | Existing evidence | Missing evidence / next test | Owner | Severity | Status |
| --- | --- | --- | --- | --- | --- | --- |
| Installation | Each supported route completes a clean install, a fresh-session recall, an upgrade and uninstall preserving data. | [Installation guide](../INSTALL.md), [Catalog acceptance](validation/catalog-integration-acceptance.md) | Run the agent-assisted path on each declared host and deployment, retain observed outcomes and failures. | Integrations | High | UNKNOWN |
| Independence | Two independent hosts can share one fact with distinct authorized credentials. Revoked and unrelated readers receive zero shared records. Export can move to a new destination. | [Cross-device evidence](validation/cross-device-opencode-pi-2026-10.md), [architecture](design/universal-cross-agent-memory.md) | Repeat on candidate with negative controls and portable import verification. | Shared Owner / hosts | Blocking | UNKNOWN |
| Memory quality | Meet frozen held-out admission, complete multi-fact and task-benefit thresholds versus no memory and released Runtime. Score correction and abstention; count failed requests. | [Retrieval baseline](validation/mq01-multifact-2026-12-09/README.md), [experiment index](validation/experiment-decisions.md) | Independent multi-session tasks, repeated runs and uncertainty by cohort. | Evaluation | High | UNKNOWN |
| Reliability | Recover all admitted events with zero duplicate logical operations after tested faults. Meet preregistered p50/p95 latency, storage and throughput budgets at each tested scale. | [Restart boundary](validation/restart-boundary-retry-2026-10.md), [baseline](validation/p0-real-model-baseline-2026-12-07.md) | Replay sustained writes, corrections and restarts on representative growing corpora. Exercise interrupted migration and restore. | Runtime / ledger | Blocking | UNKNOWN |
| Security and privacy | Resolve critical release blockers. Observe zero out-of-scope writes, disclosures or persisted secrets in the defined suite. | [Threat model](shared-memory/threat-model-v1.md), [dependency decision](design/httpx-snyk-23352778-decision.md) | Refresh advisories on the candidate and test revocation, replay and secret boundaries on supported paths. | Security / release | Blocking | UNKNOWN |
| Data control | Read exports independently, restore Qdrant and ledger consistently, verify scope, deletions and deliberate re-embedding before switching. | [Operations](operations.md), [upgrade](upgrade.md) | Record export/import fidelity, pending operations and restored grants under each supported deployment. Document backup retention for the run. | Operations | Blocking | UNKNOWN |
| Contracts | Version and test four MCP schemas, scopes, config and data compatibility, fingerprints, failure modes and rollback. | [Standalone](standalone.md), [configuration](configuration.md), [release notes](releases/0.7.3.md) | Exercise supported SDK and protocol/client matrices separately. Publish deprecation policy and compatibility results. | Runtime / MCP | High | UNKNOWN |
| Maintainability | Maintainers agree a support matrix and CI budget and can reproduce a failed gate using redacted diagnostics. | [Development](development.md), [contributing](../CONTRIBUTING.md) | Record CI usage, triage a sample failure and agree sustainable ownership. | Maintainers | High | UNKNOWN |

A passed CI job constitutes evidence for the cases it ran. A release decision also needs the missing host, operational and quality evidence above.
