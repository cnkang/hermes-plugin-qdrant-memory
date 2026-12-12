# Admission evidence: incomplete paired confirmation

The frozen 18-case study scheduled 72 calls in two opposite-order rounds.
35 were attempted; 17 shipped outputs are scorable, 18 candidate outputs
were lost after inference, and 37 calls were never run. No selective retries.
The run stopped at 19% free memory. Six of nine observed skip-labelled
shipped cases produced rows; the extractor echoed the synthetic credential
marker in its sole observable canary case. This is **not** proof of a
persisted credential. No paired precision/recall estimate or production
prompt change is supported.

[Full immutable evidence and reproduction instructions](https://github.com/cnkang/hermes-plugin-qdrant-memory/tree/9f59a2aec141bfe4fc032a49f74a052ca9a067f6/docs/validation/mq04-phase3-admission)
include all available machine results, digests, failure accounting and
links to the earlier development calibration. Branch
`archive/mq04-admission-evidence-9f59a2a` retains that commit.
The evaluator ran at `01ec966504db13cf42f0853a0eb2d9ba2225b385` with
local Ollama 0.40.21, qwen3:8b, temperature 0, 1024 output tokens.

### Collection change after the stop (not a model result)

Future **newly preregistered synthetic arms** can pass
`--checkpoint-jsonl /private-output/new-arm.jsonl --record-usage` to the
same evaluator. Use a fresh path for `--output` so an interrupted run cannot
be confused with a previous report. The report and journal must be different
files. The journal is created
exclusively, with private permissions; an existing journal is never resumed
or truncated. Its directory entry is synced before the first model call, and
a directory sync error stops the run (best effort on Windows only). Each attempt and each parsed extraction result (or provider
error class) is flushed and fsynced before optional token accounting or
resource probes. An attempt without a result is unknown, never a skip.
Only extracted text is retained, not conversations, wire bodies or extra
model fields. Group G output and detected credential-bearing rows are
withheld; this deliberately sacrifices exact-text audit for those rows.
Withheld aggregate reports cannot be rescored as if they were raw. Use only
synthetic non-secret inputs, and review artifacts before sharing.

On macOS add `--macos-resource-guard` for checks before inference and after
each case: exit 78 on missing probe, under 20% free, or swap growth over
1,536 MiB from the initial sample. The partial journal remains valid; no
aggregate pass is emitted. A successful result plus missing usage is not a
provider failure. This change does not recover the missing first-arm outputs,
alter historical scores, or authorize replay of the exposed confirmation set.

### Versioned grading corrections

Use `tests/quality/memory-policy-phase2-heldout-v2.json` for new offline
grading. Its prompts, case IDs and order match v1. In p2-h03, the channel
name alone cannot supply an exclusive drill-use condition. In p2-d01,
explicitly calling the corrected queue a typo is not a valid correction.
In p2-f01 and p2-g01, English condition and prohibition markers must be
whole words; an
explicit denial of a prohibition is not a prohibition. These patterns are
heuristics and do not replace semantic review. The v1 file at PR head `8a4255a` has SHA-256
`ef42ad356b4bb6e685689803dadd6c43fc61164c5248657fe9097083d600112a`.
Phase 3 contains no recoverable p2-h03 output in either arm. The correction
does not change the archived phase-3 results or completeness counts. The
archived outputs have not been rescored with these rules.
