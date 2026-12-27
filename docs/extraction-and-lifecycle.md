# Extraction admission and memory lifecycle

This document describes development changes after Runtime 0.8.1, based on
development commit `ac38e4b`. See the
[guarded admission experiment](validation/mq04-guarded-admission-v1/README.md)
for the evaluated source hashes and results.

## Optional guarded extraction

The default extraction instructions and admission behavior remain unchanged.
An operator can enable either or both of these options in `qdrant-memory.json`:

```json
{
  "extraction": {
    "admission": "guarded",
    "instructions": "clarified"
  }
}
```

`extraction.admission=guarded` validates automatic candidates and applies
lightweight English and Chinese rules for chatter, temporary requests,
unconfirmed assistant or tool content, rejected options, outdated facts,
attribution, sensitive information, prompt injection, and lost project or time
scope. It also removes duplicates that differ only in case, whitespace or final
punctuation. Existing semantic relation checks still run.

If an extracted candidate requests replacement without evidence of a user
correction, guarded admission retains it only as an ordinary candidate. The
correction evidence must appear in the user statement supporting that candidate
or in an immediately adjacent, related correction clause. An unresolved
contradiction is stored as a separate linked conflict, as in the default Runtime.
Explicit memory tools are not subject to these automatic admission rules.

Guarded admission rejects automatic candidates that have no original user
statement, with reason `missing_source`. This includes pre-extracted Owner
candidate submissions that omit user context. Such clients can submit the raw
turn instead. A pre-extracted replacement that supplies `replacement_context`
is checked only against that supplied excerpt. Default admission continues to
accept authorized pre-extracted Owner candidates as before.

Each rejection increments a durable `admission_<reason>` counter. Until the
event completes, its ledger payload also contains the candidate index, reason
code and explanation, without copying the rejected text. Completed event
payloads are scrubbed by the existing retention rules.

`extraction.instructions=clarified` adds guidance to the existing extraction
request. Neither option adds an LLM call. Guarded admission reuses the existing
deduplication search. The rules are heuristics and can reject valid paraphrases
or admit unsupported content.

## Lifecycle ordering

Automatic extraction does not replace an existing record whose `updated_at` is
later than the event. It also does not add a linked conflict to such a newer
record. Equal timestamps retain the existing behavior. A later direct user
correction and an explicit exact-ID edit can still intentionally revert a fact.

Session-end and pre-compression extraction revisit earlier transcript content.
These supplementary events use the earliest retained event time of the session
when checking deletion fences. If the session has no earlier retained event,
they cannot restore previously deleted matching content. They also preserve
existing related records that changed after the session began. A new direct
turn or an explicit add can recreate a deleted memory.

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
