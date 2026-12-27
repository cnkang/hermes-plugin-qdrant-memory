# Moving, renaming, and cloning Hermes profiles

This page describes Qdrant Memory at development commit `ac38e4b` (release
0.8.1), checked against Hermes v1.0.1 (`1432f26`), v1.1.1 (`4f19896`), and main
(`95e707d`).

## Risk when moving or renaming a profile

The embedded ledger namespace is derived from the collection name and the
resolved absolute path of the embedded Qdrant directory. Moving a profile,
renaming it, importing it, or restoring it to another path therefore selects a
different ledger namespace. The original ledger rows remain in
`qdrant-memory/state.db`, and the copied vectors remain readable, but the Runtime
does not see the original rows.

As a result, the moved profile can:

- hide pending and failed events, so those events are not recovered;
- stop applying previous deletion fences, removing a safeguard against replaying
  older writes for deleted content;
- lose the record that a session was quarantined or belonged to particular
  authors;
- stop seeing an interrupted reset or scoped deletion;
- treat the destination's saved upgrade policy as missing.

Protected Owner policies bind both the profile home and the destination. A
moved protected Owner refuses to start with its original policy. An ordinary
private writer at the new path looks up the account registry under the new
namespace, so do not use relocation to bypass protected ownership.

## Risk when cloning a profile

Hermes `--clone` and `--clone-all` copy `qdrant-memory.json` and the
`qdrant-memory/` directory, including embedded memories and the ledger. Cloning
also copies `.env`, which can contain the source profile's credentials.

- An embedded clone contains a separate copy of the source's private memories.
  Its ledger has the same visibility problem described above.
- An embedded clone with an absolute `qdrant.path` still points to the original
  storage directory.
- A Server or Qdrant Cloud clone points to the same endpoint, collection, and
  user scope. Its ledger namespace is unchanged because remote namespaces do not
  depend on the profile path. The clone can read and write the source's remote
  memories if it has the credentials.
- Copied shared-memory settings and credentials can give the clone access to the
  same shared spaces.

Hermes performs these copies before calling `on_profile_created()`. That hook
does not say whether the profile is a clone. Profile import does not call it.
`on_profile_renamed()` runs only for a Hermes rename, and Hermes logs and ignores
errors from both hooks. Neither hook covers manual moves or restored backups.

## Recommended procedure

### Keep an existing profile

Keep the profile at its original absolute path. If you need a different label,
use a presentation-only display name where Hermes supports one. Restore a
complete backup to the same absolute path.

Before any backup, stop Hermes, the Gateway, and all CLI or MCP processes using
the profile. Copy `qdrant-memory.json`, the complete `qdrant-memory/` directory,
any external embedded storage, and the authorization material needed to reopen
the profile. Back up remote Qdrant separately through its own snapshot procedure.
See [portability](portability.md#backup-and-restore).

### Recover a profile that was already moved

1. Stop every process that can use the moved profile. Do not initialize or clear
   its collection.
2. Make a stopped backup of the moved profile as it is now.
3. If the original path is available, move the complete profile back to that
   path. For a Hermes rename, rename it back to the original name.
4. Run `doctor`, `stats`, and `verify` for the restored profile and check that
   previous events and permissions are present before restarting agents.

If the moved profile was already used, it may contain new ledger entries under
the new namespace. Moving it back makes the original entries visible again and
hides the entries created at the new path. Keep both backups and leave agents
stopped until a maintainer reviews the two sets of entries. Do not edit ledger
rows, delete ownership claims, or reassign protected policies manually.

### Create an independent profile

1. Create a fresh Hermes profile without cloning.
2. Configure a new embedded directory or a new, explicitly authorized Server or
   Cloud collection, and give the profile its own credentials.
3. If the new profile should receive selected memories, export those memories
   from the original profile and import them with
   `migrate mem0 --source-json ... --dry-run`, then repeat without `--dry-run`
   after reviewing the result. Verify the imported records and scopes.
4. Configure sharing separately with new grants.

A portable export contains readable memories only. It does not transfer the
ledger, deletion fences, pending work, or sharing grants. Retain the original
profile and its complete backup.

If you already cloned a profile, stop the clone before using it. If the clone
contains private data or credentials that its users should not have, restrict
access to that copy and rotate exposed credentials as appropriate. Check the
source profile before revoking a shared credential, because revoking it also
affects the source.

## Requirements for a future fix

A safe relocation feature needs an explicit operator command that works for
rename, import, and restore. It must preserve event and operation identities,
deletion fences, quarantine, reset intents, and policy records, and refuse to
merge namespaces that both contain data. Protected destinations need a separate
explicit reauthorization. Preventing accidental cloning also requires a Hermes
change that excludes or separates provider data before the clone is published,
or that tells the provider whether a new profile was cloned.
