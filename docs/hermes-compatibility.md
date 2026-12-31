# Hermes Native compatibility matrix

Runtime 0.9.0 is under qualification. See the [candidate compatibility and rollback notes](releases/0.9.0.md) before testing an upgrade.

This review covers Qdrant Memory development commit `ac38e4b` (release 0.8.1)
and the recall-status and dashboard changes developed alongside this document.
The Hermes revisions are:

| Host | Commit |
| --- | --- |
| Minimum v1.0.1 | `1432f26bd6df5474ce36fb3c77acf4555de283c7` |
| Latest stable v1.1.1 | `4f19896848cf7d09d934ec99c12f1c2e6c7de6ec` |
| Main | `95e707d1a2d73f8624480957e192a7bdb4cb6e5b` |

The interface is declared in Hermes `agent/memory_provider.py`. All listed hooks
exist in all three hosts except `bind_store()`, which was added after v1.0.1.
The catalog entry at the reviewed main commit pins Qdrant Memory to
`7d015a3892fa865d9c0e22700c8576e9575681c3`; this review does not change that pin.

## MemoryProvider hooks

| Hook | Classification | Behavior and decision |
| --- | --- | --- |
| `name` | Fully supported | Returns the stable discovery name `qdrant-memory`. |
| `is_available` | Fully supported | Checks local configuration and dependencies without contacting services. |
| `initialize` | Fully supported | Binds one profile, acquires the destination writer lease, and opens one Runtime. Cleans up failed attempts. |
| `bind_store` | Worth adding | Stable and main provide a bounded, redacted, profile-checked reader for the current session. See history assessment below. |
| `unavailable_reason` | Fully supported | Returns a generic setup hint without credentials. |
| `system_prompt_block` | Fully supported | Returns static instructions and marks recalled memory as untrusted. |
| `prefetch` | Fully supported | Returns authorized private cache entries and fresh authorized shared records. |
| `queue_prefetch` | Fully supported | Queues a generation-checked search on the existing serial worker. |
| `recall_status` | Fully supported | Reports the number of complete records returned by the latest foreground prefetch. See indicator limitations below. |
| `sync_turn` | Fully supported | Durably admits primary human turns with author attribution; skips bot and non-primary writes. |
| `get_tool_schemas` | Partially supported | Hermes reads schemas at registration, before initialization. A Native Owner initialized later exposes its Owner schemas only if schemas are requested again. |
| `handle_tool_call` | Fully supported | Dispatches through the same Runtime and enforces the Native Owner grant. |
| `shutdown` | Fully supported | Drains work within a deadline and retains writer ownership until resources close. |
| `on_turn_start` | Fully supported | Updates per-turn author scope, quarantines unattributed turns, and clears the previous recall indicator. |
| `identity_signature` | Requires upstream changes | Configuration changes do not rebuild cached Gateway agents. Hermes currently releases the old agent asynchronously, which can make the replacement fail to acquire the writer lease. |
| `on_session_end` | Fully supported | Extracts supplementary transcript data only when a single author is proven. |
| `on_session_switch` | Fully supported | Preserves continuation restrictions, handles resets and rewinds, and invalidates recall. |
| `on_pre_compress` | Fully supported | Implements checkpoint API v2. Mixed or unknown history is stored under a neutral scope; required checkpoints propagate failures. |
| `on_delegation` | Not recommended | Subagent output is untrusted model output. The callback carries no parent-session or author identity. |
| `get_config_schema` | Fully supported | Supplies `hermes memory setup` fields and marks credentials as secrets. |
| `save_config` | Partially supported | Merges partial updates and writes atomically. It does not itself prevent an operator from saving incompatible embedding settings; Runtime checks the fingerprint at startup. |
| `on_memory_write` | Fully supported | Mirrors built-in add, replace, and remove notifications using hashes of previous content. Hermes converts patches to replacements. |
| `backup_paths` | Worth adding | Default storage is inside `HERMES_HOME`. A custom embedded path outside that directory is omitted from host backups. |
| `on_profile_created` | Requires upstream changes | The hook runs after publication and does not distinguish a fresh profile from a clone. Cloning can copy memory data and remote destinations. |
| `on_profile_renamed` | Requires upstream changes | Renaming changes the absolute embedded path and therefore the ledger namespace. Import and restore have no equivalent hook, so a complete fix must cover all relocation paths. |
| `read_config_fields` | Worth adding; depends on PR #247 | Inherits the default in PR #246. [PR #247](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/247) adds the dashboard panel, which returns declared non-secret settings and credential-presence markers. |
| `write_config_fields` | Worth adding; depends on PR #247 | Inherits the default in PR #246. [PR #247](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/247) adds validated partial updates before an atomic write. |

The plugin has no separate use for host-specific hooks beyond this interface.
Remote Qdrant storage itself cannot be backed up through `backup_paths()`;
operators need the server or Cloud backup procedure.

## Recall indicator

Hermes runs external prefetch on a context-preserving thread and then calls
`MemoryManager.describe_recall()` on the calling thread. In
`agent/turn_context.py`, the agent emits that indicator through `_emit_status()`
only when the combined prefetch result is nonempty. This behavior exists in all
three reviewed hosts.

The plugin records counts while rendering complete records, including private
records containing newlines and shared records removed by budget limits.
Background cache refreshes do not publish indicators. The status contains only
the fixed label `Qdrant Memory`, a count, and the default glyph.

Hermes can skip calling the provider for an empty query, a refused profile, or a
closed prefetch gate. A normal agent turn clears the indicator in
`on_turn_start()`. A direct `MemoryManager` caller that skips the provider can
still observe the preceding indicator; eliminating that case requires Hermes to
clear or ignore status itself. Hermes also does not notify a provider when its
external prefetch times out. The plugin reads the deadline from the known
Hermes prefetch thread when available and discards late results. If Hermes
replaces oversized output with a preview, the plugin returns count zero, which
Hermes displays as a generic indicator.

With `plugins.isolation: host`, the provider runs in a separate process and cannot
see the Hermes prefetch frame. In that mode the plugin does not receive the host
timeout or spill limit, so a late result can retain an indicator and a preview
can report an exact count. Passing these limits through the host interface would
remove this limitation.

The plugin publishes an indicator only if the recall generation and delivery
fence are still valid. Reading the indicator also rechecks Native Owner read
permission.

`recall_status()` has no session argument. The plugin therefore retains only the
latest started foreground call and suppresses that indicator if it belongs to a
session other than the provider's current session.

## Gateway identity

The Gateway already includes the incoming `user_id` and `user_id_alt` in its
agent cache signature. The plugin binds its home at initialization, takes the
initial user from Hermes or configured scope, and applies each turn's author.
Its agent identifier comes from plugin configuration.

The plugin loads `qdrant-memory.json` once per initialization. Gateway cache
checks include `memory.provider` but do not inspect that separate file, so a
long-running Gateway can retain old scope, destination, or sharing settings.
The Gateway also memoizes one uninitialized provider per provider name across
profiles; any future signature must resolve the active profile on every call.

`gateway/session_execution.py` releases an evicted agent on a daemon thread and
then builds its replacement. Automatically invalidating the cache would therefore
risk `WriterBusyError`. Hermes should release the previous memory writer before
constructing the replacement. After that, an identity signature can return a
namespaced, non-secret revision of the active profile's configuration, without
opening storage or contacting services. Until then, restart the Gateway after
changing plugin configuration.

## History and delegation

`SessionHistory.read()` in stable and main limits reads to 1–100 recent messages,
checks the calling profile, redacts text, and expires at shutdown. The returned
messages contain only role and text, without author identities.

A future opt-in or shadow reader could use at most a few recent messages to
resolve incomplete queries or provide extraction context. It should read only
after `_transcript_scope()` proves a single-author history, discard credential
content, cap total characters, and clear its state on session switch, rewind,
and shutdown. It must not persist additional copies by default. The minimum host
would continue using the messages already supplied to `sync_turn()` and
`on_pre_compress()`.

Delegation notifications arrive on the parent through
`agent/subagents/results.py`. They do not identify the parent session or the
human author, and a delayed notification could arrive after a session switch.
Do not store these results as user facts. If delegation evidence is added later,
keep it opt-in, bounded, and explicitly labeled as untrusted subagent output.
Existing pre-compression checkpoints already receive the host's normalized
evidence.

## Profiles, backups, and credentials

- Default embedded vectors and the SQLite ledger live under
  `<HERMES_HOME>/qdrant-memory/`. Hermes includes this directory in profile
  backups. A custom embedded path outside the profile is not declared to Hermes.
  Hermes supports external backup paths only beneath the user's home directory,
  and a declared path also becomes an allowed restore destination.
- The embedded ledger namespace includes the resolved absolute storage path.
  Moving or renaming a profile preserves the vector files but selects a different
  ledger namespace. Pending events, deletion fences, and session quarantine in
  the old namespace then become invisible to the new Runtime.
- Hermes cloning copies both `<provider>/` and `<provider>.json`. For this plugin,
  that includes the embedded data and ledger. A cloned remote configuration keeps
  the same endpoint, collection, and scope. Cloning configuration also copies
  `.env`, which can reuse credentials.
- Profile import does not call `on_profile_created()`. Imported absolute paths
  can still point to the original profile. Importing onto an existing profile is
  refused by Hermes.
- Deleting a Hermes profile removes its directory. External embedded directories,
  Server collections, and Qdrant Cloud collections remain. There is no provider
  deletion hook.
- Native Owner policies bind a destination and are checked during initialization.
  Automatic reassignment would undermine that authorization.

Operators should stop all writers and make a coherent backup before cloning,
moving, or restoring a profile. Give each clone its own destination and
credentials, and authorize sharing separately. A future relocation feature should
be an explicit, transactional migration that preserves deletion fences and
quarantine, refuses conflicting destination namespaces, and never migrates remote
data or reassigns permissions automatically.

See [profile lifecycle](profile-lifecycle.md) for the relocation, cloning, and
recovery details.

## Configuration surfaces

Directory installations expose root `config_schema.py`; wheel installations
expose `qdrant_memory/config_schema.py`. Hermes loads either file by path to find
`CONFIG_SCHEMA`. The declared panel proposed in
[PR #247](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/247) uses
`storage=STORAGE_PROVIDER`, so it reads and writes the plugin's nested configuration.

The older Desktop/Dashboard setup surface uses `get_config_schema()` and
`save_config()`. Its reader looks for flat keys in the nested JSON and can
therefore show defaults instead of stored values. `hermes memory setup` also
starts from Hermes configuration rather than the plugin's nested file.
The declared panel in PR #247 reads the nested configuration and avoids both problems.

Managed setup creates only a new private embedded profile and refuses to adopt an
existing one. The maintenance CLI uses the same Runtime and writer lease.
Neither path should be invoked automatically by profile lifecycle hooks.
