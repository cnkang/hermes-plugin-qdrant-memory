# Realistic multi-session memory workflows v1

[Protocol](protocol.md) and [dataset](dataset.json) were frozen before
generation. Dataset SHA-256:
`0b9e16da6976eb2eb050c10662fdc4a26860f12b34c726d435c35820c81b370d`.
The runner fix in commit `522532a` only corrected record-ID capture before any
generation. It did not change the dataset, questions, expected values or
scoring.

## Results

| Lane | Exact / scheduled | Answered cases | Correct abstentions | Required sources in top 8 | Failed case |
| --- | ---: | ---: | ---: | ---: | --- |
| [A, no memory](A.jsonl) | 2/12 | 0/10 | 2/2 | N/A | All ten answerable cases abstained |
| [B, public Runtime 0.7.3](B.jsonl) | 11/12 | 9/10 | 2/2 | 10/10 | Case 12: values `["PKG5", "run SMOKE9"]` instead of `["PKG5", "SMOKE9"]` |
| [C, development source](C.jsonl) | 11/12 | 9/10 | 2/2 | 10/10 | Case 12: identical formatting miss |

| Lane | Input / output tokens | Retrieval p50 / p95 ms | End-to-end p50 / p95 ms |
| --- | ---: | ---: | ---: |
| A | 1320 / 180 | N/A | 563.32 / 698.93 |
| B | 3226 / 266 | 1652.24 / 1959.66 | 4794.22 / 5224.81 |
| C | 3226 / 266 | 1652.13 / 1923.53 | 4788.13 / 6016.67 |

All 36 local generations completed without retries or provider errors. Both
memory lanes preserved the exact corpus after update and deletion, skipped the
replayed first record with the same ID, returned no foreign records and
produced zero forbidden or stale code hits. Both selected the authoritative
region and retention policy and kept the deleted ticket and unverified lesson
out of supported answers.

Case 12 is a strict-grading miss, not a memory-content miss. The returned
values contain the expected code inside the phrase `run SMOKE9`. A post-hoc
code-containment sensitivity view scores both memory lanes 12/12, while the
frozen primary scorer stays 11/12. Do not read that sensitivity view as a new
primary score or as evidence that public and development differ.

## Interpretation

On this bounded realistic cohort, public Runtime 0.7.3 applied project
decisions, corrections, rejected options, authority differences, deletions and
handoffs through explicit tools. Development source produced the same rankings,
answers, tokens and latency band. No quality difference supports changing a
default or ranking. No production memory, real host session, automatic
capture, multi-host grant, credential revocation or GUI flow was used.

The remaining failure is model output formatting under strict exact-code
grading. A later study could test a grader that accepts contained codes, or a
host prompt that requests bare codes, but such a change must be frozen before
generation and must not be retrofitted to this dataset.

## Reproduction

Use an isolated Python 3.11 environment per memory lane, local Ollama with
`qwen3-embedding:4b` and `qwen3:8b`, and a disposable embedded Qdrant store.
For lane B install `hermes-plugin-qdrant-memory==0.7.3` from PyPI. For lane C
install the Runtime source at `7ac8b4ea4c31b53722fd159cf8539d19719167ff`.
Pin `qdrant-client==1.20.1` in both lanes. Copy the unchanged
`scripts/evaluate_final_answers.py` helper into `scripts/` at a working root and
put that root on `PYTHONPATH`.

```sh
python docs/validation/mq-realwork-v1/pilot.py A > A.jsonl
python docs/validation/mq-realwork-v1/pilot.py B > B.jsonl
python docs/validation/mq-realwork-v1/pilot.py C > C.jsonl
python docs/validation/mq-realwork-v1/summarize.py A.jsonl B.jsonl C.jsonl
```

Provenance recorded in each journal: Python 3.11.15, macOS 27.3 arm64,
qdrant-client 1.20.1, HTTPX 0.29.0, Ollama 0.40.22, generation model digest
`500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41`, embedding
digest `df5bd2e3c74cd8d069d21dc038f1b359fcdc9458fce1c99bd43c9eb1518ff907`.
Latencies are nearest-rank summaries from
`qdrant_memory.quality_metrics.latency_summary`. They describe one local
machine with model loading and contention included.
