# Memory lifecycle and corrections

This document describes development changes after Runtime 0.8.1, based on
development commit `ac38e4b`.

## Lifecycle ordering

Automatic extraction does not replace an existing record whose `updated_at` is
later than the event. It also does not add a linked conflict to such a newer
record. Equal timestamps retain the existing behavior. A later direct user
correction and an explicit exact-ID edit can still intentionally revert a fact.

Session-end and pre-compression extraction revisit earlier transcript content.
These supplementary events use the earliest retained event time across the
session and its recorded continuation ancestors when checking deletion fences.
The resolved boundary is saved with the prepared event for recovery. If the
session has no earlier retained event, supplementary extraction cannot restore
previously deleted matching content. Sessions that existed before continuation
links were recorded have unknown lineage and receive the same conservative
treatment until an explicit session reset. Supplementary extraction also
preserves existing related records that changed after the session began. A new
direct turn or an explicit add can recreate a deleted memory.

Deleting a corrected record fences earlier committed content of that same
record as well as its final content. The fence uses retained content hashes;
it does not retain the deleted text. Paraphrases of deleted content are not
guaranteed to match these hashes.

Automatic corrections preserve record-level metadata, including `project` and
custom fields. They remove annotations tied to the previous value:
`valid_from`, `valid_until`, `confidence`, `last_confirmed_at`, `source_type`,
`supersedes`, `truncated` and `conflicts_with`. Explicit edits continue to
preserve metadata as before.

Owner automatic capture rechecks the current grant before extraction, before
preparing writes and before committing them. Revoked, expired or changed
capture authority cancels unapplied capture. A write already applied before a
lost acknowledgement is acknowledged during recovery. Credential rotation for
the same active authority does not revoke capture.

Each event-generated operation records its originating event in the same SQLite
transaction. Opening an existing ledger links its pending operations to their
events in an additive upgrade. If an Owner capture operation cannot be linked to
an authorizing event, it remains failed for operator reconciliation unless the
write was already applied. This also applies to a legacy unlinked deletion of an
Owner record. A legacy explicit shared deletion remains recoverable through its
durable request receipt. If revocation occurs after a builtin replacement
deleted the previous mirror, the replacement and its event remain failed with
reason `capture_reconciliation_required`. An operator can restore authorization
and explicitly retry, or reconcile the missing memory through an authorized
explicit write.

## Optional metadata

Schema v1 already has an open `metadata` object. The following optional fields
can therefore be stored and exported without a migration, new collection or
embedding fingerprint change:

| Field | Meaning |
| --- | --- |
| `valid_from` | Inclusive start of the fact's validity, as a timestamp with time zone |
| `valid_until` | Exclusive end of the fact's validity, as a timestamp with time zone |
| `supersedes` | Identifier of a previous record |
| `source_type` | `user`, `assistant`, `tool`, `document`, `import` or `unknown` |
| `confidence` | Number from zero to one, distinct from importance |
| `project` | Descriptive project name; never an authorization grant |
| `last_confirmed_at` | Time the fact was last confirmed |

`Runtime.add_annotated(text, scope, metadata)` validates and stores these fields
through the existing writer. If the same text already exists, the ordinary
explicit-add deduplication returns the existing record without changing its
metadata. `qdrant_memory.memory_metadata.validity(metadata, at)` classifies a
record as future, current or expired.

These annotations are descriptive. Existing records remain valid without them,
and retrieval does not automatically hide expired records. Corrections still
replace the current value in place; this change does not create a historical
version store. `source_type` supplied as metadata is descriptive and does not
grant authority.
