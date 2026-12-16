# MCP compatibility for other agents

This project primarily supplies Hermes Agent's native memory plugin. Its optional
MCP adapter makes the same durable backend available to other agents without
Hermes. Hermes keeps automatic turn extraction and prefetch. MCP provides
explicit memory operations.

## What the client receives

| Tool | Input | Behavior |
|---|---|---|
| `qdrant_memory_search` | `query`, optional `category` | Search the configured scope. Return memory IDs, scores and provenance. |
| `qdrant_memory_add` | `text` | Persist an explicitly authorized fact or preference. |
| `qdrant_memory_update` | exact `id`, replacement `text` | Replace a memory after checking its existing scope. |
| `qdrant_memory_delete` | exact `id` | Delete a memory after checking its existing scope. |

The server supports MCP initialization, tool discovery and tool calls through
the official Python SDK over local **stdio**. Runtime 0.7.3 declares the
SDK 1.x/2.x range (`mcp>=1.30,<3`). The unreleased Runtime 0.8.0 development
line requires Python SDK 2.x (`mcp>=2.3,<3`) and removes SDK 1.x production
code; legacy MCP protocol clients remain supported via SDK 2.x negotiation.
Tools use the same store, embedding
pipeline, ledger, retry/recovery rules and writer lease as the Hermes plugin.
Only these four tools are advertised. No resources or prompts are advertised.
Maintenance, export, migration, reset and bulk deletion remain operator CLI
operations. This private adapter has no HTTP/SSE listener. Runtime 0.4.0 also
offers a separate, opt-in authenticated loopback owner and stdio bridge. See
[shared memory](shared-memory/README.md). Do not expose that owner through a
public proxy.

## Python SDK and protocol compatibility

| Version | Python MCP SDK policy | MCP protocol support |
| --- | --- | --- |
| Published Runtime 0.7.3 | `mcp>=1.30,<3` (SDK 1.x and 2.x accepted) | Legacy and modern negotiation as recorded for 0.7.3 |
| Runtime 0.8.0 and later (unpublished target) | `mcp>=2.3,<3` only; SDK 1.x production branches removed | Legacy protocol clients (for example `2025-11-25` initialize) and modern SDK 2.x clients (`2026-07-28`) |
| Published MCP distribution 0.3.7 | Pins Runtime 0.7.3 and keeps its historical dependency statement | Unchanged |

The Python SDK version is separate from the MCP wire protocol version, the MCP
client application version and the Qdrant Memory package version. Stopping
SDK 1.x support does not stop supporting older MCP protocol clients: SDK 2.x
servers must pass the legacy interoperability acceptance gate before a
release. Developers embedding the Python SDK 1.x client library should upgrade
to SDK 2.x or run this server in an isolated MCP server environment. Do not
treat the unpublished 0.8.0 range as a PyPI installation option.

Every tool string is limited to 65,536 UTF-8 bytes before normalization, hashing,
embedding or storage, across native, standalone and shared entry points. This
transport limit also applies when payload truncation is configured. Payload
limits can be stricter. It does not change the four advertised tool schemas.

## Connect a client

Runtime **0.2.0** published the MCP interface. **0.2.1** fixes explicit writes
of highly similar texts without an LLM. **0.2.2** supports SDK 1.x and 2.x.
**0.3.0** adds the optional offline CPU embedding and guided setup commands.
**0.4.0** adds the opt-in authenticated shared owner and its stdio bridge.
**0.5.0** adds the separate HTTPS MCP gateway and device authorization.
Use the following pinned installation.
The older v0.1.0 release and its
Hermes catalog installation do not supply this new entrypoint. Install the
versioned Runtime with the optional `mcp` extra:

Runtime 0.7.3 is published on
[PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.7.3/). The
[published 0.7.2 guide](https://github.com/cnkang/hermes-plugin-qdrant-memory/blob/v0.7.2/docs/mcp.md)
documents the previous release. A source preview is not a PyPI release.

```bash
python3 -m venv /private/path/qdrant-env
/private/path/qdrant-env/bin/python -m pip install \
  'hermes-plugin-qdrant-memory[mcp]==0.7.3'
```

Use Python 3.11+. On Windows, use the environment's `Scripts` executables.
Configure a private profile and reachable embedding service using
[standalone setup](standalone.md#profile-configuration), then run:

```bash
/private/path/qdrant-env/bin/qdrant-memory --home /private/path/profile init
/private/path/qdrant-env/bin/qdrant-memory --home /private/path/profile doctor
```

Choose the client's settings scope deliberately. For Codex CLI:

```bash
codex mcp add qdrant-memory -- /private/path/qdrant-env/bin/qdrant-memory \
  --home /private/path/profile mcp
codex mcp list
```

For other clients, configure the launcher with these values in that client's
settings format:

```text
command: /private/path/qdrant-env/bin/qdrant-memory
args: ["--home", "/private/path/profile", "mcp"]
```

Let the client start the process. Verify connection and discovery of all four
tools, then request an authorized search. Registration alone does not establish
a working connection. Keep stdout reserved for MCP traffic. Diagnostics use stderr.
The [agent setup guide](https://github.com/cnkang/skills/blob/main/qdrant-memory/references/agent-setup.md)
covers host-specific commands. MCP works independently of the companion skill.
The skill supplies recall/edit/maintenance instructions and permission boundaries.

## Identity and shared memory

The operator selects the profile and credentials before the MCP process starts.
Tool input and client names cannot override its user/agent scope. An exact ID
does not permit access outside that scope. Protect the profile directory and
launcher configuration. Stdio scope is not an internet authentication system.

For sequential sharing by the same authorized user, use the same profile,
collection, embedding pipeline and `scope: {"user_id": "my-user", "agent_id": null}`.
Explicit agent IDs remain private partitions. Close one MCP session before
opening another against that profile: the server holds its writer lease for
its entire lifetime. Independent profiles/hosts do not share a distributed lock.
For concurrent clients, use the separate [shared owner](shared-memory/README.md)
introduced in Runtime 0.4.0, with explicit credential-bound grants and one owner
process. Reusing a private profile is still sequential and is not distributed
coordination. Runtime 0.5.0 provides an optional Native Owner lifecycle path.
See [Native Owner setup](shared-memory/remote-owner.md#native-hermes-owner).

## Evidence and limits

The [validation record](validation.md#source-preview-validation-2026-10-12)
links the tested source revision. It records 27 standalone contracts across
Linux, macOS and Windows with Python 3.11/3.14. The contracts include real CLI
subprocesses and official MCP clients. The companion skill also has isolated local Codex CLI, OpenCode
and Pi integration checks and shared/private scope E2E.

| Agent | Verified boundary |
|---|---|
| Hermes | Native provider/lifecycle and maintenance integration. MCP is optional. |
| Codex CLI 0.160.0 | MCP discovery and actual add/search calls through its app-server. |
| OpenCode 2.0.24 | Saved CLI registration plus explicit API connection/inventory. Automatic project activation is not certified. |
| Pi 1.1.0 | CLI connection/tool discovery and SDK skill loading with a scripted model fixture. |
| Claude Code and other compatible clients | Setup guidance/protocol compatibility. No local host/model certification recorded. |

These tests establish transport, storage and scope behavior without live model
inference. They do not certify every agent/model's recall decisions. MCP does
not automatically extract conversations or replace the Hermes lifecycle.
