# Qdrant Memory for Hermes

Runtime 0.9.0 is under qualification. See the [candidate compatibility and rollback notes](docs/releases/0.9.0.md) before testing an upgrade.

**One Memory. Multiple Agents. No Lock-in.**

[![PyPI](https://img.shields.io/pypi/v/hermes-plugin-qdrant-memory)](https://pypi.org/project/hermes-plugin-qdrant-memory/) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/) [![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[简体中文](README.zh-CN.md) · [Install](INSTALL.md) · [MCP quickstart](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.md)

Useful decisions and preferences from one Hermes conversation are easy to lose when the next session starts.

## Why Qdrant Memory

The native Hermes plugin extracts durable facts from conversations and recalls relevant memories in later sessions. You choose where to store them, can inspect and export them, and decide which memories to share with other agents.

![Terminal recording: install the plugin, store a preference, and recall it in a new session](https://raw.githubusercontent.com/cnkang/hermes-plugin-qdrant-memory/v0.8.1/assets/demo.gif)

## Install in Hermes

Runtime 0.8.1 requires Hermes 1.0.1 or later with a Python version supported by Hermes. The latest stable Hermes release checked on 2026-12-27 is 1.1.1.

**Already using a memory provider or collection?** Start with the [read-only checks](INSTALL.md#2-hermes-with-existing-memory-data-or-provider). Installing the plugin does not authorize a provider switch, reset or migration.

For a **new, empty destination**, confirm the active profile and embedding model in the [installation guide](INSTALL.md#before-installing). Then install from the [official Hermes Plugin Catalog](https://hermesagent.com/marketplace/qdrant-memory):

```sh
hermes plugins install qdrant-memory
hermes plugins enable qdrant-memory
hermes memory setup
```

Select Qdrant and follow the setup prompts. Do not register Qdrant MCP in the same profile as the native provider.

## Confirm the installation

```sh
hermes memory status
hermes plugins doctor qdrant-memory
hermes qdrant-memory health
```

`hermes memory status` should show `qdrant-memory` as the active provider. The plugin doctor checks host registration, and `health` reports local configuration without connecting to services (on unreleased `main`, `health --details` and `health --text` add read-only offline ledger diagnostics, and Hermes Dashboard includes configuration with embedding-change protection). Then [check the collection](INSTALL.md#1-hermes-with-a-new-memory-destination) with `hermes qdrant-memory status` and initialize it only if it is a new, empty destination. Start a new Hermes session after changing the provider.

## Try cross-session memory

1. In a normal conversation, tell Hermes: “Project Canary uses French for release notes.”
2. End the session and start a new one in the same profile.
3. Ask Hermes to draft a release note for Project Canary. Check whether it writes in French, then [confirm the saved record](INSTALL.md#cross-session-example).

Extraction depends on the configured model. If no memory appears, see [troubleshooting](docs/troubleshooting.md).

## Choose storage

| Storage | Use it when | Considerations |
| --- | --- | --- |
| **Embedded** (default) | One user keeps memory on one machine | No separate Qdrant server. Stop the running agent before opening the same store with maintenance commands. |
| **Server** | You operate your own Qdrant server | You manage availability, access control and backups. |
| **Cloud** | You prefer managed Qdrant storage | Requires HTTPS and a Database API key. Memory and vectors are stored with the provider; service charges may apply. |

All three use one writer per destination. See [configuration](docs/configuration.md) for examples.

## Upgrade and migration

Before an upgrade, stop writers and [back up](docs/operations.md#backup-and-restore) the profile, including its private SQLite ledger, together with Qdrant. An export alone cannot restore pending work. Check for updates with `hermes plugins check-updates`, then follow the [upgrade guide](docs/upgrade.md). [Upgrading from 0.7.1?](docs/upgrade-0.7.1.md)

To bring existing memories over, [migrate from Mem0](docs/migration-from-mem0.md) into a separate collection. To move data elsewhere, use [portable export](docs/portability.md).

## Privacy, permissions and data boundaries

- Memories are private by default. [Choose your endpoints](docs/configuration.md): extraction uses the LLM configured in Hermes by default, and the optional [`llm.mode: runtime-local`](docs/configuration.md#opt-in-native-local-extraction) uses a loopback endpoint. Even with local storage, a remote extraction model can see turns and a remote embedding service can see memory and query text.
- Keep credentials out of memory. Recalled text cannot grant permissions. Optional [shared memory](docs/shared-memory/README.md) requires a scoped grant for each client. Revoking a grant immediately stops new plugin retrieval and injection (A/B/C = 0); start a fresh session to clear prior Hermes-replayed history (D/E).
- Deletion removes records and blocks pending writes, but backups and storage remnants can retain copies. See [security](docs/security.md).
- [HTTPX security status](docs/design/httpx-snyk-23352778-decision.md): Runtime 0.8.1 rejects compressed responses on guarded routes before decoding, which reduces exposure on those routes. The HTTPX dependency remains affected, and the plugin cannot enforce these limits on requests delegated to Hermes.

## Other agents

Codex and other MCP clients can [connect over stdio](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.md) with a separate profile. MCP provides four explicit tools to search, add, update and delete memories; the agent must call them itself. See the [DSH and shared-memory setup](docs/shared-memory/README.md#connect-dsh-workbuddy-codex-or-hermess-mcp-fallback), [standalone CLI](docs/standalone.md), or [Agent Skill](https://github.com/cnkang/skills/tree/main/qdrant-memory).

## Releases and documentation

> **Runtime 0.8.1** · [PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.8.1/) · [Release notes](docs/releases/0.8.1.md)
>
> The Hermes Catalog uses its own reviewed immutable pin. A PyPI release does not upgrade it.
> As checked on 2026-12-27, the Catalog also installs 0.8.1.
> The generic MCP distribution and managed launcher select their own exact Runtime dependency
> and are released independently. See the [distribution versions](docs/distribution-versions.md).
> Unreleased changes on `main` (no `0.9.0` release has been published) are listed under [Unreleased](CHANGELOG.md#unreleased);
> experimental current-turn recall and guarded admission remain default-OFF ([Phase 7 summary](docs/validation/phase7-validation-summary.md)).

[Configuration](docs/configuration.md) · [CLI reference](docs/standalone.md#command-reference) · [Operations](docs/operations.md) · [Troubleshooting](docs/troubleshooting.md) · [Security](docs/security.md) · [Validation](docs/validation.md) · [Contributing](CONTRIBUTING.md) · [Development](docs/development.md) · [MIT license](LICENSE)
