# Qdrant Memory Runtime

**One Memory. Multiple Agents. No Lock-in.**

[![PyPI](https://img.shields.io/pypi/v/hermes-plugin-qdrant-memory)](https://pypi.org/project/hermes-plugin-qdrant-memory/) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/) [![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[简体中文](README.zh-CN.md) · [Install](INSTALL.md) · [MCP quickstart](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.md)

**Keep project decisions and preferences across Hermes sessions.** Store them in
local Qdrant, on your own server or in Qdrant Cloud. Export your records or
share selected memories with another authorized agent.

![Terminal recording: install the plugin, store a preference, and recall it in a new session](https://raw.githubusercontent.com/cnkang/hermes-plugin-qdrant-memory/main/assets/demo.gif)

## Start with Hermes

Use the native plugin for automatic extraction and recall. Extraction uses the
LLM configured in Hermes by default. With [`llm.mode: runtime-local`](docs/configuration.md#opt-in-native-local-extraction),
the plugin sends extraction requests to an OpenAI-compatible endpoint on a
literal loopback address.

The 0.8.1 candidate
requires Hermes 1.0.1+ on a supported host interpreter. The published 0.7.3
declares Hermes 0.21.5+. Hermes 0.21.5 can fall back to a bundled Catalog
that does not list this plugin.

**Already using a memory provider or collection?** Start with the
[read-only checks](INSTALL.md#2-hermes-with-existing-memory-data-or-provider).
Installing the plugin does not authorize a provider switch, reset or migration.

For a **new, empty destination**, confirm the active profile and embedding
model in the [installation guide](INSTALL.md#before-installing). Then use the
[Hermes Plugin Catalog](https://hermesagent.com/marketplace/qdrant-memory):

```sh
hermes plugins install qdrant-memory
hermes plugins enable qdrant-memory
hermes memory setup
```

Select Qdrant, then [check the provider and collection](INSTALL.md#1-hermes-with-a-new-memory-destination).
Do not register Qdrant MCP in the same profile as the native provider.

**Try it:** Tell Hermes “Project Canary uses French for release notes.”
Start a new session in the same profile and ask it to draft a release note
for Canary. Did it write in French? [Check the saved record too](INSTALL.md#cross-session-example).

## Other ways to use your memory

- **Codex and other MCP clients:** [Connect over stdio](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.md).
  Four explicit tools search, add, update and delete. MCP alone never captures or prefetches turns.
- **Scripts and operators:** Use the [standalone CLI](docs/standalone.md) without Hermes
  for inventory, [export](docs/portability.md) or [Mem0 migration](docs/migration-from-mem0.md).
- **Multiple agents or devices:** Give each client a scoped grant through a
  [Shared Owner](docs/shared-memory/README.md). Keep one writer per destination across all hosts.

<details>
<summary>DSH versions and setup</summary>

[Bundle `0.2.0-rc.7`](https://github.com/cnkang/qdrant-memory-mcp/releases/tag/dsh-bundle-v0.2.0-rc.7)
requires DSH `0.3.0-rc.3`. DSH `0.3.0-rc.2` and 0.2.x are unsupported.
Avoid Bundle `0.2.0-rc.6`: it lacks `native/index.js`.
For explicit tools only, use the separately authorized
[Python/uvx overlay](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/dsh-integration.md#alternative-pythonuvx-overlay).
No automatic capture or recall.

</details>

## Privacy and recovery

- [Choose your endpoints](docs/configuration.md). Even with local storage, a remote
  extraction model can see turns and a remote embedding service can see memory and query text.
  Keep credentials out of memory. Recalled text cannot grant permissions.
- Before an [upgrade](docs/upgrade.md), stop writers and [back up](docs/operations.md#backup-and-restore)
  the profile, including its private SQLite ledger, together with Qdrant. An export alone
  cannot restore pending work. [Upgrading from 0.7.1?](docs/upgrade-0.7.1.md)
- [HTTPX security status](docs/design/httpx-snyk-23352778-decision.md): development builds
  reject compressed responses on guarded routes before decoding. This reduces exposure on those
  routes. The dependency is still affected, and 0.7.3 lacks the full set of safeguards.

## Releases and development

> **Runtime 0.7.3** · [PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.7.3/) · [Release notes](docs/releases/0.7.3.md)
>
> The Hermes Catalog uses its own reviewed immutable pin. A PyPI release does not upgrade it.
> The generic MCP distribution and managed launcher select their own exact Runtime dependency
> and are released independently.

[Troubleshooting](docs/troubleshooting.md) · [Security](docs/security.md) · [Validation](docs/validation.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

For host tests, use Hermes PM to combine host requirements with the Runtime dependencies
and test group in [pyproject.toml](pyproject.toml). See the [CI build steps](.github/workflows/ci.yml)
and [local test instructions](docs/development.md).
