# Distribution versions

Checked on 2026-12-27 against GitHub Releases and tags, PyPI, npm, the MCP
Registry and the official Hermes Catalog. Each channel is released independently.
The machine-readable record used by the documentation checks is
[distribution-versions.json](distribution-versions.json).

| Channel | Publicly installable version | Runtime | Notes |
| --- | --- | --- | --- |
| [Runtime on PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.8.1/) and [GitHub](https://github.com/cnkang/hermes-plugin-qdrant-memory/releases/tag/v0.8.1) | 0.8.1 | 0.8.1 | Release commit `7d015a3892fa865d9c0e22700c8576e9575681c3`. Native Hermes requires 1.0.1+. |
| [Hermes Plugin Catalog](https://hermesagent.com/marketplace/qdrant-memory) | 0.8.1 | 0.8.1 | Live Catalog and Hermes 1.1.1 bundled Catalog use commit `7d015a3892fa865d9c0e22700c8576e9575681c3`. Hermes 1.0.1 bundles 0.7.3 as an offline fallback. |
| [MCP distribution](https://pypi.org/project/qdrant-memory-mcp/0.4.0/) and MCP Registry | 0.4.0 | 0.8.0 | `io.github.cnkang/qdrant-memory` is active and latest in the Registry. |
| [Launcher on npm](https://www.npmjs.com/package/@cnkang/qdrant-memory-launcher/v/0.1.0-rc.18) | 0.1.0-rc.18 | 0.8.1 | Published prerelease; npm `latest`. Locks grpcio 1.86.1. |
| [DSH Bundle](https://github.com/cnkang/qdrant-memory-mcp/releases/tag/dsh-bundle-v0.2.0-rc.10) | 0.2.0-rc.10 | 0.8.1 | Published prerelease using Launcher 0.1.0-rc.18. Supports DSH 0.3.0-rc.3 and 0.3.0-rc.4. |
| [Codex marketplace plugin](https://github.com/cnkang/qdrant-memory-mcp/tree/118543bdb760d88ca0cf687c85bac032f29f68a3/plugins/qdrant-memory) | 0.1.5 | 0.8.0 | Uses MCP 0.4.0 and Skill 0.4.10. Available from the project's Codex marketplace; not submitted to the public plugin directory. |
| [WorkBuddy Connector](https://github.com/cnkang/qdrant-memory-mcp/releases/tag/workbuddy-v0.2.7) | 0.2.7 | 0.8.0 | Uses Launcher 0.1.0-rc.16 and Skill 0.4.10. |
| [Skills snapshot](https://github.com/cnkang/skills/releases/tag/skills-20261220.1) | skills-20261220.1 | 0.8.1 | Contains Qdrant Memory Skill 0.4.11. |

## Unpublished and fallback states

- **Development `main`:** after `v0.8.1`, [main `ac38e4b`](https://github.com/cnkang/hermes-plugin-qdrant-memory/tree/ac38e4b255ab0bc848ddadb9c34c90b02c5bb91b)
  contains unpublished dependency updates and a shared HTTP response helper.
  Its optional CPU extra pins FastEmbed 0.10.0; published Runtime 0.8.1 pins
  FastEmbed 0.9.1. See [local embedding](local-embedding.md).
- **WorkBuddy 0.2.8:** the `workbuddy-v0.2.8` tag prepares a draft with Launcher
  0.1.0-rc.18, Runtime 0.8.1 and Skill 0.4.11. It has no public GitHub release.
  Use published 0.2.7.
- **DSH Bundle 0.2.0-rc.9:** available on npm with Launcher 0.1.0-rc.17, without
  a GitHub release. Use rc.10. Bundle 0.2.0-rc.6 is deprecated because it lacks
  `native/index.js`.
- **DSH host:** npm lists DSH 0.4.0-rc.1 as latest. DSH 0.3.0-rc.5 and the 0.4.0
  prereleases are outside the support range declared by Bundle 0.2.0-rc.10.
- **Hermes host:** 1.0.1 is the minimum supported version and 1.1.1 is the latest
  stable release checked. Canary builds are prereleases. The
  [0.8.1 release evidence](https://github.com/cnkang/hermes-plugin-qdrant-memory/releases/tag/v0.8.1)
  records native installation and upgrade on Hermes 1.0.1 and a specific
  Hermes `main` commit.

A prerelease suffix such as `-rc.10` describes the maturity of a package; it does
not mean the package is unpublished. A Git tag alone does not establish a public
release. The version actually installed also depends on the selected channel,
an existing environment and, for Hermes, the Catalog source.

## Checking documentation

Run `python scripts/check_docs_versions.py` to check current documentation against
the recorded versions without network access. Add `--hermes /path/to/hermes-agent`
to compare the recorded Catalog pin with that Hermes checkout's bundled Catalog.
Historical release notes, experiments and validation records retain the versions
they describe. Update this record only after verifying publication; changing it
does not publish a release or change an official Catalog pin.
