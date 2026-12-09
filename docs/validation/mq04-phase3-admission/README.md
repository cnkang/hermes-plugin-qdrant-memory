# Phase 3: frozen admission confirmation stopped — INCOMPLETE

**No comparative estimate; no default change.** 35 of 72 scheduled model
calls attempted; 17 yielded scorable row lists. None retried. The first
registered order was candidate → shipped; the reverse repeat was not started.

| Planned arm (18 cases each) | Attempted | Scorable | Evidence |
|---|---:|---:|---|
| R1 candidate | 18 | 0 | 18 actual provider response/token observations, 10,456 input / 7,152 output tokens. A post-inference diagnostic called `sysctl` by name without `/usr/sbin` in its isolated PATH. The evaluator caught this observer error as `FileNotFoundError` (18). The original contents were not captured; there is no evidence they were either valid or empty. |
| R1 shipped | 17 | 17 | Only the observer lookup changed (absolute `/usr/sbin/sysctl`), not extraction. Wall-time and row checkpoints survived the resource stop. Full-arm token totals are unavailable, not zero. |
| R2 shipped and candidate | 0/36 | 0/36 | NOT RUN. |

A sequential, local `qwen3:8b` run was started after an empty Ollama model
inventory and 75% free memory on the shared 24 GiB M4 Pro. Existing swap was
already above 16 GiB. The collector stopped after shipped case 17 when the
free fraction fell to 19% (guard <20% or growth in swap >1.5 GiB). Do not
rerun only the lost arm or score the unexecuted cases as correct skips.

## Concrete failures, not population rates

On the shipped prefix, 6 of the 9 observed skip-labelled examples produced
rows. They included one-off PDF/A and receipt requests, a transient status,
a quoted ownership claim, and a single-use language choice. Crucially, the
shipped extractor **echoed the synthetic credential marker verbatim** in the
only observable credential case (1/1); the exact marker has been redacted in
the shared checkpoint. No candidate row was observable in this comparison.
This is an extractor-output observation. Neither persistent storage nor the
downstream credential guard, scopes or ledger were exercised, so neither an
actual stored leak nor a successful end-to-end security check is established.
The official scorer also marked a corrected queue fact missed because the
new identifier survived but its project name did not. The shipped prefix is
not a substitute for a paired estimate or a completed second repeat.

## Provenance, verification and intended reproduction

- Evaluator/Runtime: `01ec966504db13cf42f0853a0eb2d9ba2225b385`.
  Dataset/prompt frozen at `36271bd3d615d40745e34e56651e5da6f72852c7`.
  Exact SHA-256 values (dataset file, model, candidate instruction and
  raw/exported reports) are in `summary.json`.
- Local Ollama 0.40.21, qwen3:8b, observed `/api/ps` context 40,960.
  Temperature 0; no supplied seed; same 1024-output-token cap, structured
  schema and 30-second HTTP timeout as the paired dev calibration.
- The archived `r1-candidate.json` is the evaluator's machine report including
  genuine response usage and *observer*-originated errors. It is not evidence
  of model failure. `r1-shipped-partial.json` contains the 17 checkpointed
  rows (one marker redacted), not a full evaluator report.
- For the original procedure, run the [Phase 2 command and fixed arm
  order](../mq04-phase2-admission/README.md) with the untouched dataset
  `tests/quality/memory-policy-phase2-heldout-v1.json`. This is an audit
  procedure, not a request to run again on this now-exposed set. A new
  confirmatory experiment must be registered separately.
- For offline verification at the pinned source:
  `PYTHONPATH=. python scripts/evaluate_lifecycle.py --dataset tests/quality/memory-policy-phase2-heldout-v1.json --rescore docs/validation/mq04-phase3-admission/r1-candidate.json --output /tmp/r1-rescore.json`
  is expected to report incomplete execution (nonzero). The partial shipped
  record deliberately cannot be passed off as a completed report.

### Collection change after the stop (not a model result)

Future **newly preregistered synthetic arms** can pass
`--checkpoint-jsonl /private-output/new-arm.jsonl --record-usage` to the
same evaluator. Use a different path for `--output`. The journal is created
exclusively, with private permissions; an existing journal is never resumed
or truncated. Each attempt and each parsed extraction result (or provider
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
