# Troubleshooting

Run maintenance commands in the same active profile as the agent. Stop the agent
first when using embedded Qdrant. Commands report sanitized error types rather
than remote response bodies, so inspect service health and configuration directly
without pasting credentials into logs or issues.

Start with `hermes memory status`, `hermes plugins doctor qdrant-memory` and
`hermes qdrant-memory health` (Runtime 0.8.0 and later). These checks do not prove
that a memory was stored and recalled. See the [CLI reference](standalone.md#command-reference).

Use `hermes logs --level WARNING --since 1h` or `hermes logs errors` to inspect
Hermes logs for extraction and background failures. Review and redact logs before
sharing them.

Both the Hermes CLI and the standalone CLI include a stable `code` and recovery
`message` for known errors. If `doctor`, `stats` or `verify` cannot reach a service,
the error identifies `embedding` or `qdrant` in `service`, with code
`embedding_unavailable` or `qdrant_unavailable`. Check that service and rerun the
command. These errors do not include endpoints, credentials, stored memories or
queries. MCP commands continue to send startup errors only to stderr.

## Readable offline diagnosis

```bash
hermes qdrant-memory health --text
hermes qdrant-memory health --details
qdrant-memory --home "/path/to/profile" health --text
```

These options extend the existing `health` command. They read local settings,
the Hermes provider selection, embedded collection metadata and existing ledger
counts, including while an embedded Hermes session holds its storage lock.
They do not contact services, initialize storage or repair data. The report omits memory contents, queries and
credentials. When Hermes is running, SQLite may update its shared-memory
coordination file; if the writer closes during the check, SQLite can leave empty
coordination files behind. Stored ledger data remains unchanged.

Use the findings to distinguish pending extraction, failed background work,
interrupted recovery, incompatible embedded dimensions and work recorded for
another destination. The offline report does not verify the embedding fingerprint
or remote connectivity; run `hermes qdrant-memory doctor` for those checks.
It also cannot determine whether a particular live turn recalled a memory or
whether the model used it. The plain `health` command retains its original
settings-only JSON report.

When an answer does not use an expected memory, check in this order:

1. Run the offline detailed check above to find pending extraction or failed writes.
2. Run `hermes qdrant-memory doctor` to check connectivity, embeddings and the
   collection fingerprint.
3. Use `hermes qdrant-memory list` with the intended user and agent scope to see
   whether the memory exists there. Shared memories additionally require an
   active grant.
4. If the memory exists, search for it explicitly. Automatic recall can return
   nothing when its cache is not ready or no result passes the relevance filter.
   If the memory reaches the model but the answer ignores it, the model may not
   have used the supplied context.

| Symptom | Checks and recovery |
| --- | --- |
| Catalog installs an older Runtime | Hermes falls back to a cached or bundled Catalog when the live Catalog is unavailable. Hermes 1.0.1 bundles Runtime 0.7.3. Restore network access and check `hermes plugins check-updates`; see [distribution versions](distribution-versions.md). |
| Hermes rejects the plugin because of its host version | Published Runtime 0.8.1 requires Hermes 1.0.1 or later. Upgrade Hermes before updating the plugin. |
| Provider not discovered | Confirm the directory is named qdrant-memory under the active profile's plugins directory and contains the root entry point. Confirm a compatible Hermes host and dependencies prepared by Hermes PM. Restart the runtime. |
| Embedding connection or timeout error | Check the configured base URL and service process. For default Ollama, confirm qwen3-embedding:4b is provisioned. Fix service availability before retrying failed work. |
| Dimension, distance or fingerprint mismatch | Restore the previous pipeline configuration, or create a separate compatible target collection and migrate explicitly. Do not change the live collection schema or delete its identity point. |
| Nonempty collection has no trusted fingerprint | It is not a plugin-managed target. Use a new collection. Import legacy memories through migration rather than reusing an unknown schema. |
| Embedded store already accessed | Another client owns the local persistence lock. Stop the agent and other maintenance commands. Never remove lock files while their process is alive. |
| `WriterBusyError` / `writer_busy` during `init`, `migrate` or `retry` | Another process holds this profile's destination writer lease. Check `hermes gateway status` and `hermes gateway list`, exit CLI sessions with `/exit`, or stop the foreground/background gateway cleanly. Wait for its workers to exit, then retry. Never delete a lock file. See the [migration stop/resume/restart procedure](migration-from-mem0.md#json-export-plan-stop-writers-migrate-and-restart). |
| Provider initialization failed or a tool reports `writer_busy` | The failed provider does not acknowledge automatic writes or required checkpoints. It cannot reach missing Ledger/Runtime resources. Prefetch may be empty and explicit tools return a structured unavailable error. Identify and stop the competing writer, then restart the affected Hermes process or Gateway if the Host does not reconstruct providers. This Runtime does not poll a busy lease in the background. A same-instance retry is safe only after initialization cleanup completes and the Host explicitly calls `initialize` again. |
| Dry-run succeeds but real migration is refused | Dry-run only plans the source. It does not acquire writer ownership or probe target services. Stop target writers before real migration, including for Server/Cloud. Do not clear the collection or delete lock/ledger files. |
| Cloud authentication/setup failure | Check HTTPS, endpoint and Database API key permissions in the active secret scope. A Cloud management key is not a Database API key. Authentication errors are not retried as transient transport failures. |
| Recall is temporarily empty | The cache may not be populated yet or has been invalidated by a session/author change. Use the explicit search tool to check scoped stored memories. A cache miss performs no synchronous service call. |
| Session-end/compression does not extract new facts after restart | Historical authorship cannot be established from the latest turn alone. Supplementary extraction stays disabled until the host explicitly starts or resets a fresh transcript. Explicitly attributed per-turn writes and scoped tools remain available. See [security](security.md). Do not edit provenance or quarantine records to bypass this boundary. |
| FAILED ledger rows | Correct the service/configuration error, stop the agent if embedded, run retry, and restart the provider for raw-event extraction. Use stats to confirm state transitions. |
| Missing migration operation | Preserve the ledger and source export. Re-run without resume to create a fresh source plan, then verify. Never mark the damaged manifest complete by editing counts. |
| `reset_recovery_required` | A previously authorized collection clear was interrupted. Stop every writer and rerun `init` for the same destination to resume it. Preserve the ledger/reset intent. Recovery continues the destructive reset. Verify before restarting. |
| `scope_delete_recovery_required` | A previously authorized scoped deletion was interrupted. Stop writers and rerun `delete-all --confirm` for the same scope to resume it. Other commands and provider startup fail closed until the intent clears. |
| `scope_delete_legacy_intent` | A pre-versioned deletion intent cannot be distinguished safely. Nothing resumes automatically and no data was modified. Resolve it explicitly. `delete-all --user <user> --resolve-legacy single_agent --confirm` deletes only the literal agent id `*`. `--resolve-legacy all_agents --confirm` deletes every agent scope of the user, but only when the recorded agent is `*` or absent. |
| `migration_superseded` | Later mutation/deletion invalidated migration records. Verification returns nonzero. Repeated resume will not restore deleted memories. Inspect the manifest and intent before deliberately importing without `--resume`. |
| `migration_incomplete` | Verification found failed or missing records, so it reports incompleteness instead of conflicts. Recover with `--resume --retry-failed` first. Superseded conflicts are reviewed only after failed work is resolved. |
| Migration has failed and superseded records | Incomplete work takes precedence over conflict reporting (`migration_incomplete` under `--verify`, the incomplete progress line otherwise). Correct failed work and run `--resume --retry-failed --verify`. Superseded records remain conflicts and need separate review. |
| Migration verification fails despite matching count | Check the manifest's missing/mismatched IDs. Counts do not establish identity or payload correctness. Preserve the source and rerun the appropriate snapshot. |
| Oversize memory rejected | Inspect text, metadata and total UTF-8 byte limits. Truncate is explicit and applies only to text. Metadata and total payload limits still fail. |

## Recovery procedure

For WriterLease conflicts, first check whether another Hermes CLI session, Desktop
App, Gateway, or maintenance command is still writing to the destination. On the
same machine, inspect the relevant profile and Gateway process status. Also check
other machines that target the same Server or Cloud collection. Stop writers
through their normal shutdown path and wait for their workers to exit. A lock file
can remain on disk after its operating-system lock is released. The file's
presence alone does not establish that a process is alive. Never delete it to
force ownership.

The failed Provider enters a diagnostic unavailable state. It safely refuses
durable turn writes and required compression checkpoints instead of reporting
success, while prefetch may return empty and tools report a sanitized error. Once
the conflict is gone, restart the affected Hermes process/Gateway unless its Host
has a supported provider-reconstruction path. The Runtime permits explicit
same-instance initialization after cleanup, but it does not run an automatic
background retry loop. Verify the active profile with `status`, `doctor`, `stats`
and `verify` after recovery. Preserve the Ledger and Qdrant collection.

WriterLease protects local processes for a profile/destination. It is not a
distributed fencing token: stop independent writers on every host that targets
the same destination. Do not infer safe multi-writer behavior from a Qdrant
Server or Cloud endpoint.

```bash
hermes qdrant-memory status
# Stop interactive/foreground writers; for an installed background gateway:
hermes gateway status
hermes gateway stop
hermes gateway status
hermes qdrant-memory doctor
hermes qdrant-memory stats
hermes qdrant-memory retry
hermes qdrant-memory verify
```

Only after recovery and verification succeed, restart the background service if it
ran previously:

```bash
hermes gateway start
hermes gateway status
```

`retry` commits prepared operations but cannot perform trusted LLM extraction from
raw events in maintenance mode. Start the configured provider again to process those
events. `verify` validates existing target records and the latest migration manifest.
It does not rewrite damaged records or create a missing collection.

For migration-specific failure recovery, use the original source and flags:

```bash
hermes qdrant-memory migrate mem0 --source-json /path/to/export.json \
  --target-collection hermes_qdrant_memory --resume --retry-failed --verify
hermes qdrant-memory verify --collection hermes_qdrant_memory
```

Keep writers stopped while running migration recovery. The [migration guide](migration-from-mem0.md)
includes the complete shutdown, verification and restart sequence, including foreground
gateways. Profile-local locks do not stop writers in another profile home on the same
machine or writers on other machines. Stop all writers targeting that destination.

## CI failures

CI adds the Snyk Python resolver tooling through Hermes PM separately from the
plugin's runtime requirements. Fork scans remain skipped and the required
aggregate gate fails deliberately.
A skipped automated-review status does not certify a code review.
See [CI services](ci.md) for onboarding and quality-gate behavior.
