# Standalone CLI and MCP

The repository now supplies a host-independent runtime alongside its Hermes
plugin. Runtime 0.2.0 published these interfaces. Runtime 0.2.1 fixes explicit
writes of highly similar texts. Runtime 0.2.2 adds MCP SDK 1.x/2.x
compatibility. Runtime 0.5.0 adds the opt-in shared owner. The optional offline
CPU embedding and guided setup commands remain available. The following pinned
installation uses 0.8.1.
The distribution name remains `hermes-plugin-qdrant-memory`. Hermes users install the native plugin from the official Hermes Plugin Catalog
first; see the [installation guide](../INSTALL.md).

Runtime 0.8.1 is published on
[PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.8.1/). The
[published 0.8.0 guide](https://github.com/cnkang/hermes-plugin-qdrant-memory/blob/v0.8.0/docs/standalone.md)
documents the previous release. A source checkout is not a PyPI release.

```bash
python3 -m venv .venv
# POSIX; on Windows use .venv\Scripts\python.exe and the Scripts command directory.
.venv/bin/python -m pip install 'hermes-plugin-qdrant-memory[mcp]==0.8.1'
.venv/bin/qdrant-memory --help
```

`mcp` is an optional extra using the official Python MCP SDK (`>=1.30,<3`). The
ordinary CLI needs only the base dependencies. Installation is an operator
action. Loading a skill does not install the runtime or alter host settings.

## Profile configuration

`--home PATH` selects a directory containing `qdrant-memory.json` and its own
`qdrant-memory/state.db`, writer leases and embedded storage. The default is
`~/.qdrant-memory`, independent of `HERMES_HOME`, Hermes profiles and Hermes
secrets. Configuration uses the same schema and validation as the plugin.
Missing config uses defaults. Malformed JSON fails closed. Validation runs
before creating storage or contacting a service.

Create the directory and this configuration yourself, choosing the identity
and embedding pipeline intentionally. The example requires a running Ollama
service with the named model already installed:

```json
{
  "schema_version": 1,
  "scope": {"user_id": "my-user", "agent_id": "my-agent"},
  "qdrant": {"mode": "embedded", "collection": "qdrant_memory"},
  "embedding": {
    "mode": "plugin",
    "provider": "ollama",
    "model": "qwen3-embedding:4b",
    "base_url": "http://127.0.0.1:11434",
    "dimensions": 2560,
    "distance": "Cosine"
  }
}
```

Defaults use `local-user` and the no-agent scope (`agent_id: null`). Relative
Qdrant paths resolve against the home. `server`/`cloud` and `openai-compatible`
embedding settings remain supported. See [configuration](configuration.md).
Only the trusted operator environment resolves `QDRANT_URL`, `QDRANT_API_KEY`
and `EMBEDDING_API_KEY` (or configured `*_env` names). Python callers may inject
`secret_reader` into `load_standalone_config` or `open_runtime`. Empty/unset
keys never fall through to Hermes. API-key transport validation remains active.
Keep credentials out of config examples, skills, prompts and committed files.

## Scoped explicit operations

Explicit add uses exact canonical-text hash deduplication within the configured
scope, without an LLM. Different texts remain separate even at similarity 1.0.
Hermes automatic extraction retains factual relation adjudication. Exact-ID
update remains an authorized replacement. Existing schema, IDs and fingerprints
are compatible. No migration is needed. Do not change the embedding pipeline
or collection during an upgrade. Use Hermes's native installer for its plugin.

```bash
qdrant-memory --home /path/to/profile status
qdrant-memory --home /path/to/profile init
qdrant-memory --home /path/to/profile add --text 'Prefer concise explanations'
qdrant-memory --home /path/to/profile search --query 'explanation preference'
qdrant-memory --home /path/to/profile search --query 'preferences' --category preference
qdrant-memory --home /path/to/profile update --id EXACT_ID --text 'Prefer examples'
qdrant-memory --home /path/to/profile delete --id EXACT_ID
```

Success results are JSON on stdout. Failures return nonzero, sanitized JSON on
stdout and diagnostics on stderr. Exact IDs confer no authorization: update and
delete refuse memories outside the configured user/agent scope. Search/add/
update/delete expose no identity override flags. Hermes retains its own caller
scope and automatic extraction/prefetch hooks. Standalone supplies explicit
operations without automatic lifecycle extraction or a host LLM dependency.

All existing maintenance/migration grammar is available, including `health`, `status`,
`init`, `stats`, `doctor`, `verify`, `retry`, `list`, `export`, `delete-all`,
`upgrade plan|apply|resume|status` and
`migrate mem0`. These commands are trusted operator operations and retain their
scope-selection/confirmation/export-overwrite rules. The new standalone CLI
contains explicit `--source-json`, `--source-config` and `--output` paths. These
paths must stay within the operator invocation working directory. The CLI
resolves symlinks and parent segments before it reads content or contacts
storage. Invoke the command from an explicitly authorized source/export
directory (for example, `cd /path/to`)
to import sources outside the profile. The working directory is chosen by the
trusted operator/host launcher. It must not be derived from an untrusted file
argument. This is argument containment, not an operating-system sandbox. The
operator-selected directory tree must be trusted against concurrent hostile
filesystem changes. Canonicalization does not hold a file descriptor open or
prevent a different process replacing a validated file/directory with a symlink
before access. Enforce an external filesystem sandbox when that stronger threat
model is required. Default profile configuration and `mem0.json` remain trusted profile
inputs. Legacy `hermes qdrant-memory` filesystem behavior is unchanged.
For noninteractive reuse,
pass `init --existing use`. `--existing clear` durably clears the entire target.
See [migration](migration-from-mem0.md) for re-embedding, manifests and resume rules.

```bash
cd /path/to # Authorize this source/export directory explicitly
qdrant-memory --home /path/to/profile migrate mem0 --source-json /path/to/memories.json --dry-run
qdrant-memory --home /path/to/profile migrate mem0 --source-json /path/to/memories.json --verify
qdrant-memory --home /path/to/profile list --user my-user --agent my-agent
qdrant-memory --home /path/to/profile export --user my-user --agent my-agent --output /path/to/export.json
qdrant-memory --home /path/to/profile delete-all --user my-user --agent my-agent --dry-run
```

The runtime shares `Runtime`, `QdrantStore`, `Ledger`, `WriterLease`, durable
mutation retries, IDs, payload schema and pipeline fingerprints with Hermes.
Interrupted reset or scope deletion blocks tools until operator maintenance
resumes the recorded operation. Startup replays admitted mutation operations
before admitting new tools. Failed replay blocks startup. Pending or failed raw Hermes turn events block every standalone tool startup
until Hermes recovers them through its trusted extraction context. Standalone
does not process or change those event rows.

## Local stdio MCP

See [MCP capabilities and connection](mcp.md) for the four-tool surface, a
versioned installation, client verification and the tested agent matrix.

Initialize the chosen profile first, then configure a client to launch:

```text
command: /absolute/path/to/venv/bin/qdrant-memory
args: ["--home", "/absolute/path/to/profile", "mcp"]
```

This serves only `qdrant_memory_search`, `qdrant_memory_add`,
`qdrant_memory_update` and `qdrant_memory_delete` with the existing schemas.
The process scope comes from operator-controlled configuration. Arguments,
MCP `clientInfo` and model text cannot select another identity. No migration,
bulk deletion or reset tool is exposed. Stdout carries MCP protocol only.
Tool failures use sanitized error results. Startup failures use stderr and a
nonzero process exit. This is a local subprocess interface, not a network
server or authentication service.

The MCP server process holds the writer lease for its whole stdio session, and
each standalone tool command takes the lease for that command. Standalone CLI
writes, Hermes providers and another MCP process must not overlap in the same
home and destination. Read-only CLI
commands do not take the lease, so stop writers before you run them on an
embedded destination. Separate homes or machines do not share
a distributed lock. Reusing a Hermes destination requires explicit matching
scope/home/ledger and a compatible embedding fingerprint. Do not point unrelated
profiles at the same remote collection and assume simultaneous writes are safe.

## Command reference

Published Runtime 0.8.1 provides the commands below. Put `--home PATH` before a
standalone subcommand. The installed Hermes plugin exposes its maintenance
commands as `hermes qdrant-memory COMMAND` for the active Hermes profile; use
`--help` on either entry point to see the commands available in your installation.
Stop the running agent before using maintenance commands on embedded storage.

| Command | Purpose |
| --- | --- |
| `health` | Offline JSON report of local setup, available since Runtime 0.8.0. Does not connect to storage or models. |
| `status` | Show the selected storage, collection, embedding and local policy state. |
| `doctor` | Check collection, embedding pipeline and index readiness. |
| `stats` | Show memory counts and ledger state counts. |
| `verify` | Verify stored payloads, vectors and the latest migration manifest. |
| `setup` | Create a new private embedded profile with an explicit embedding choice. |
| `init` | Initialize a collection. `--existing clear` deletes all data in the target and rebuilds it. |
| `search`, `add`, `update`, `delete` | Perform explicit operations in the standalone profile's fixed scope. |
| `list`, `export` | List memories or write a portable export. An export is not a complete backup. |
| `delete-all` | Delete every memory in a selected scope. Preview with `--dry-run`. |
| `migrate mem0` | Import Mem0 data; see [Mem0 migration](migration-from-mem0.md). |
| `codex` | Inspect, migrate, export or verify Codex memories, or hand them off; see [Codex memory](codex-memory.md). |
| `retry` | Retry pending or failed work after correcting the cause; see [operations](operations.md). |
| `discard-unadmitted-event` | Explicitly discard one never-admitted Native raw event. Requires `--confirm-discard`. |
| `upgrade plan\|apply\|resume\|status` | Plan, apply, resume or inspect storage policy adoption; see [upgrade](upgrade.md). |
| `prepare-model` | Explicitly download and verify the optional CPU model; see [local embedding](local-embedding.md). |
| `mcp` | Serve the four explicit memory tools over stdio. |
| `shared-serve`, `shared-mcp`, `shared-call`, `shared-doctor`, `shared-device` | Run, connect to, inspect or administer an opt-in [Shared Owner](shared-memory/README.md). |
| `remote-serve`, `remote-mcp`, `remote-call`, `remote-event` | Run or connect to an opt-in [HTTPS Owner](shared-memory/remote-owner.md). |

## Validation boundary

`tests/standalone` preserves eight installed CLI/MCP subprocess contracts and
also exercises public Python APIs plus official in-process MCP protocol clients
for schema/path refusal and startup/cleanup failures. It uses real embedded Qdrant
and a deterministic localhost embedding HTTP service. It also covers durable
scoped CRUD/restart, foreign-ID refusal, invalid-config side-effect prevention and
writer exclusion. Reset/deletion recovery, migration/export boundaries and
official MCP client initialize/list/call are included. Subprocesses actively
forbid Hermes imports and discard Hermes environment settings. The required
standalone workflow runs this suite
on Linux and Windows with Python 3.11 and 3.15, without a Hermes checkout. A
macOS Python 3.15 job runs weekly and on manual dispatch.
CI results determine platform certification. Configuring any MCP client is
protocol compatibility, not proof that every host/model behaves equivalently.
