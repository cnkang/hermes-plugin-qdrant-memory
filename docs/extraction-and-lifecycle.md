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

## Related lifecycle and metadata docs

Lifecycle ordering, deletion fences, capture-grant rechecks, recovery, and
optional schema-v1 metadata annotations are documented in
[memory lifecycle and corrections](memory-lifecycle.md).
