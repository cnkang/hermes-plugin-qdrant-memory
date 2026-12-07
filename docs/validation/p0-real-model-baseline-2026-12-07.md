# P0 real-model baseline (2026-12-07)

Synthetic-data measurements on one Grok Build VM. These numbers are not a
Mac mini M4 Pro reference baseline, not a production recall guarantee, and
not a Runtime 0.8.0 release certification.

Machine-readable copies live in
[`p0-real-model-baseline-2026-12-07/`](p0-real-model-baseline-2026-12-07/).
`summary.csv` is the flat table. JSON files are the script output. Exact
floats below are copied from those files.

Open PR #178 (`cursor/align-retrieval-topk-8-0546`, head
`7d588e7072f93e87e71abf3e2ce04be6c6d242fd`) also edits `scripts/evaluate.py`
and `scripts/evaluate_query_variants.py` to score K=1, 3, 5, 8, and 10. That
change sets legacy `mrr` to MRR@8 and searches at production `top_k` 8. This
PR keeps the evaluator search depth at 10, keeps legacy `mrr` as MRR@10, and
adds stage timing. The two diffs overlap and are not combined here.

## Environment

| Item | Value |
| --- | --- |
| Machine | Grok Build VM, KVM, Intel Xeon, 4 vCPU |
| OS | Ubuntu 24.04.5, Linux 6.18.66+ |
| Guest RAM | `MemTotal` 16387692 kB, swap 0. Boot balloon was inflated by 2621440 pages (about 10 GiB). |
| Python | 3.12.3 |
| Runtime base SHA | `27aeb15fdb2754928aa78bc927744aa6f5888c6b` (`qdrant_memory/` unchanged) |
| Package version in tree | 0.7.3 |
| Qdrant | embedded local mode of `qdrant-client` 1.20.0. No separate server process. |
| Ollama | 0.40.7, archive sha256 `7f082e625b4c334df84ed1558fe282d6d8091fe3545790aef30b3a9c50d44d41`, loopback `127.0.0.1:11434` |
| Primary model | `qwen3-embedding:4b`, digest `df5bd2e3c74cd8d069d21dc038f1b359fcdc9458fce1c99bd43c9eb1518ff907`, 2496704041 bytes, Q4_K_M, 2560 dimensions |
| Embedding fingerprint | `8b5dffffa9f5477f8d0727a7b6b50e4b755e665a3ccb6ef0b500af46614a6b91` |
| Generation model used only for the admission attempt | `qwen3:8b`, digest `500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41`, 5225388164 bytes, Q4_K_M, 8.2B |
| Hermes checkout | `NousResearch/hermes-agent` `37034c9e2285761f406b32dda91737d3c8f75592` (shallow `main`, not modified) |
| SQLite | 3.45.1 |
| httpx | 0.28.1, advisory `SNYK-PYTHON-HTTPX-23352778` still open |

Search settings for the retrieval scripts: evaluator requests `top_k=10`,
`candidate_k=24`, `hnsw_ef=128`, `exact=false`, `min_score=null`,
`rerank=false`. Embedded mode does not apply `hnsw_ef`
(`hnsw_ef_applied=false`). Production `search.top_k` remains 8. Recall@8 is
the prefix of the depth-10 ranking, not a second search.

`scripts/evaluate.py` now also records K=3 and K=8, binary nDCG at the same
windows, stage wall times, and one warm repeat of the same queries. That is
measurement wiring. It does not change `qdrant_memory` defaults. Precision in
`evaluate.py` still divides by `min(K, corpus size)`. The query-variant
script divides by K. Legacy `mrr` remains MRR@10.

Percentiles are nearest-rank. A stage with `n=1` has p50 = p95 = p99 = max;
that is the single sample, not a stable tail estimate. Completed retrieval
runs recorded `failures=0` and `timeouts=0`. A raised error aborts
`evaluate.py` before it writes JSON, so a missing file is a failed run, not
a zero.

After the first single-text embedding probe, `llama-server` RSS was 3161544 kB
and the `ollama` parent was 34008 kB. That sample is from before the fixture
scripts, not a peak over the whole session.

## What ran

| Script | Data | Result file |
| --- | --- | --- |
| `scripts/evaluate.py` | `tests/fixtures/retrieval.json` (21 memories, 24 labeled queries), model not resident before `initialize` | `retrieval-cold-start.json` |
| `scripts/evaluate.py` | same fixture, model already resident | `retrieval-warm-start.json` |
| `scripts/evaluate.py` | `tests/fixtures/retrieval-multilingual.json` (14 / 34), model resident | `retrieval-multilingual.json` |
| `scripts/evaluate.py` | `tests/fixtures/retrieval-scale-v1.json` (360 memories, 68 labeled + 4 abstention), model resident | `retrieval-scale-v1.json` |
| `scripts/evaluate_query_variants.py` | scale corpus + `tests/fixtures/query-construction-v1.json` (10 paired queries) | `query-variants.json` |
| `scripts/benchmark_recovery.py --sizes 0 1 100 1000 10000 100000` | synthetic ledger, `FakeStore`, `synchronous=FULL` | `recovery.jsonl` |
| `scripts/evaluate_lifecycle.py` | `tests/quality/memory-policy-v1.json`, `qwen3:8b` | `admission-v1.json` (execution FAIL) |
| `scripts/behavior_evidence.py` | smoke scenarios, no Skill, YaRN stand-in at context 65536, constant-vector embeddings | Q4_K_M OOM; Q3_K_M one delivered search and five misses, see below |

Each `evaluate.py` process builds a new temporary embedded collection. The
cold-start process is the one whose `model_resident_before_initialize` is
false. Its `initialize` probe is the cold model load. Searches inside that
process are warm-model searches: the probe loads the model before upsert and
search. The second process repeats the fixture with the model already
resident. `warm_repeat_search` repeats every query on the collection just
built. It is not folded into the quality averages.

## Retrieval quality

Denominators are labeled queries. Abstention queries are excluded from these
ratios and listed separately. No abstention threshold is configured. Top-score
observations are not a pass or a fail.

### `retrieval.json`, 24 labeled queries

The cold-start and warm-start processes produced the same recall, hit rate,
precision, and MRR at every reported K. Binary nDCG@8 differed:

| Run | nDCG@8 |
| --- | --- |
| cold-start process | 0.9371415641358062 |
| warm-start process | 0.937998462217606 |

The difference is in the `multi-relevant` slice (n=2): nDCG@8
0.8994307370215209 versus 0.9097135140031183. nDCG@5 also differs
(0.930973190990684 versus 0.9318300890724838). nDCG@1 and nDCG@3 match.
Recall, hit rate, and MRR match at every K, including inside that slice.
These two runs are not bit-identical rankings. The table below is the shared
recall / hit / MRR from either file.

| K | Recall | Hit rate | MRR |
| --- | --- | --- | --- |
| 1 | 0.8055555555555555 | 0.875 | 0.875 |
| 3 | 0.9305555555555555 | 0.9583333333333334 | 0.9166666666666666 |
| 5 | 0.9861111111111112 | 1.0 | 0.9270833333333334 |
| 8 | 1.0 | 1.0 | 0.9270833333333334 |
| 10 | 1.0 | 1.0 | 0.9270833333333334 |

Production cutoff is K=8. On this fixture Recall@8 equals Recall@10.

Category n for Recall@1 / Recall@8 (same in both runs): direct 12 / 1.0 / 1.0;
durability-boundary 2 / 0.5 / 1.0; hard-distinction 1 / 0.5 / 1.0;
multi-relevant 2 / 0.41666666666666663 / 1.0; multilingual 2 / 0.5 / 1.0;
paraphrase 2 / 1.0 / 1.0; privacy-lifecycle 1 / 0.0 / 1.0; recovery 1 / 1.0 /
1.0; scope-boundary 1 / 1.0 / 1.0. Several slices have n=1 or n=2.

### Multilingual fixture, 34 labeled queries

| K | Recall | Hit rate | MRR | nDCG |
| --- | --- | --- | --- | --- |
| 1 | 0.8676470588235294 | 0.8823529411764706 | 0.8823529411764706 | 0.8823529411764706 |
| 3 | 1.0 | 1.0 | 0.9411764705882353 | 0.9565799710084067 |
| 5 | 1.0 | 1.0 | 0.9411764705882353 | 0.9565799710084067 |
| 8 | 1.0 | 1.0 | 0.9411764705882353 | 0.9565799710084067 |
| 10 | 1.0 | 1.0 | 0.9411764705882353 | 0.9565799710084067 |

| Slice | n | Recall@1 | Recall@8 | Hit@8 | MRR@8 |
| --- | --- | --- | --- | --- | --- |
| en | 14 | 0.8571428571428571 | 1.0 | 1.0 | 0.9285714285714286 |
| zh | 14 | 0.8571428571428571 | 1.0 | 1.0 | 0.9285714285714286 |
| mixed | 6 | 0.9166666666666666 | 1.0 | 1.0 | 1.0 |

### Scale fixture, 68 labeled queries (360 memories)

Latency below uses all 72 queries, including 4 abstention queries. Quality
uses 68.

| K | Recall | Hit rate | MRR | nDCG |
| --- | --- | --- | --- | --- |
| 1 | 0.9007352941176471 | 0.9117647058823529 | 0.9117647058823529 | 0.9117647058823529 |
| 3 | 0.9669117647058824 | 0.9852941176470589 | 0.9411764705882353 | 0.9431019081407567 |
| 5 | 0.9889705882352942 | 1.0 | 0.9448529411764706 | 0.9516562636745979 |
| 8 | 0.9889705882352942 | 1.0 | 0.9448529411764706 | 0.9516562636745979 |
| 10 | 0.9889705882352942 | 1.0 | 0.9448529411764706 | 0.9516562636745979 |

Recall@8 equals Recall@10 and is below 1. Hit rate@8 is 1. The gap is partial
credit on multi-relevant queries, not a total miss.

| Slice | n | Recall@1 | Recall@8 | Hit@8 | MRR@8 | nDCG@8 |
| --- | --- | --- | --- | --- | --- | --- |
| en | 21 | 0.9047619047619048 | 1.0 | 1.0 | 0.9444444444444444 | 0.9586157025510218 |
| zh | 23 | 0.9565217391304348 | 1.0 | 1.0 | 0.9710144927536232 | 0.9782608695652174 |
| mixed | 22 | 0.9090909090909091 | 1.0 | 1.0 | 0.9356060606060606 | 0.9513943890033361 |
| multi-relevant | 2 | 0.125 | 0.625 | 1.0 | 0.75 | 0.5755098091139026 |

Abstention top-1 scores, n=4, no threshold: p50 0.6359597275562807, p95
0.7932783364505559, max 0.7932783364505559. Observational only.

### Query construction, 10 paired queries on the 360-memory corpus

| Variant | Recall@1 | Recall@8 | Recall@10 | Hit@8 | MRR@8 | nDCG@8 |
| --- | --- | --- | --- | --- | --- | --- |
| broad | 0.0 | 0.1 | 0.2 | 0.1 | 0.05 | 0.06309297535714575 |
| focused | 0.8 | 1.0 | 1.0 | 1.0 | 0.9 | 0.9261859507142916 |

Focused queries keep the subject. Broad queries mostly miss inside the
production window. n=10. This is one paired run, not a confidence interval.

## Latency

Search wall time is embed plus the local Qdrant query plus the evaluator's
Python around that call. Query embedding is almost all of it on these corpora.

### Cold model load versus warm initialize

| Process | Model resident before initialize | Initialize wall (ms) | Initialize probe embed (ms) | n |
| --- | --- | --- | --- | --- |
| cold-start | false | 3710.2607519999538 | 3697.6528879999933 | 1 |
| warm-start | true | 144.50690099999974 | 140.56497199999285 | 1 |

### First-pass search (model already loaded)

| Run | n | p50 ms | p95 ms | p99 ms | max ms | failures | timeouts | queries/s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| retrieval.json cold-start process | 24 | 152.15850900000305 | 175.5406380000295 | 202.5391020000029 | 202.5391020000029 | 0 | 0 | 6.369722157600361 |
| retrieval.json warm-start process | 24 | 151.14789100005055 | 177.90654099997028 | 191.48496600007547 | 191.48496600007547 | 0 | 0 | 6.38337314625809 |
| multilingual | 34 | 152.06947000001492 | 191.91694500000267 | 193.62916299996868 | 193.62916299996868 | 0 | 0 | 6.326409856080252 |
| scale (includes 4 abstention queries) | 72 | 259.1507870000669 | 300.4418049999913 | 360.96872899997834 | 360.96872899997834 | 0 | 0 | 3.826690154067483 |

Warm repeat on the same collection, scale fixture: n=72, p50
260.21300699994754 ms, p95 293.8159249999899 ms, p99 312.5168589999703 ms,
max 312.5168589999703 ms, failures 0, timeouts 0, 3.836079358517462
queries/s. The repeat did not remove the embedding cost. There is no
embedding cache in this measurement.

### Stages that were timed

Scale fixture, model resident, one new collection:

| Stage | n | p50 ms | p95 ms | p99 ms | max ms |
| --- | --- | --- | --- | --- | --- |
| initialize document embed | 1 | 122.14557999993758 | same | same | same |
| initialize Qdrant upsert | 1 | 1.299764000009418 | same | same | same |
| upsert document embed (360 texts, one outer call) | 1 | 56652.30410699996 | same | same | same |
| upsert Qdrant write | 1 | 291.22224100001404 | same | same | same |
| first-search query embed | 72 | 242.50315899996622 | 274.7612160000017 | 295.75668600000427 | 295.75668600000427 |
| first-search Qdrant query | 72 | 17.104637999977967 | 25.103692000016053 | 107.0156200000838 | 107.0156200000838 |
| warm-repeat query embed | 72 | 246.5487289999828 | 279.6576619999769 | 296.16753499999504 | 296.16753499999504 |
| warm-repeat Qdrant query | 72 | 13.280505000011544 | 23.675030999925184 | 30.138555000007727 | 30.138555000007727 |

Upsert wall for those 360 documents was 57025.054645999946 ms, 6.313014555353037
documents/s. The 21-document fixture upserted at about 5.5 documents/s
(cold-start 5.515918712361909, warm-start 5.496530887040241). On the
21-document collection, first-search Qdrant p50 was 1.4203999999722328 ms
(cold-start process) against query-embed p50 150.73144299998376 ms.

Query-variant latency, n=10, so p99 is a high rank of a small sample: broad
p50 230.9894140000779 ms, p95 = p99 = max 259.87691800003176 ms; focused p50
241.37375600002997 ms, p95 = p99 = max 349.37483600003816 ms. Failures 0.

Python RSS at the end of the scale `evaluate.py` process was 145752 kB, high
water 157340 kB. That is the evaluator process, not `llama-server`.

## Recovery ledger

`scripts/benchmark_recovery.py` on this VM. `FakeStore` acknowledges writes
and does not embed or call Qdrant. SQLite stays `synchronous=FULL`. One run
per size, so there is no percentile. Correctness `failures=0` and
`noncommitted=0` at every size. `applied` equals `pending`.

| Pending | Bounded recovery (s) | Legacy reader recovery (s) | DB bytes after reopen |
| --- | --- | --- | --- |
| 0 | 6.7e-05 | 0.000151 | 114688 |
| 1 | 0.002134 | 0.001334 | 114688 |
| 100 | 0.112445 | 0.108613 | 266240 |
| 1000 | 1.140886 | 1.065973 | 1531904 |
| 10000 | 11.939871 | 12.152039 | 13942784 |
| 100000 | 120.283592 | 116.254576 | 138575872 |

Allocation figures in the JSONL are tracemalloc peaks, not RSS.

## Admission

`scripts/evaluate_lifecycle.py` on `tests/quality/memory-policy-v1.json` with
`qwen3:8b` at `http://127.0.0.1:11434/v1`, temperature 0, `max_output_tokens`
2048. The model was already resident (the preflight below had loaded it).
OwnerLLM's HTTP client timeout is 30 seconds. The script exited 1.

| Field | Value |
| --- | --- |
| Status | FAIL |
| Cases | 49 |
| Provider failures | 49 |
| Error | `ReadTimeout` 49 |
| Cases with a result | 0 |
| Complete | false |
| Admission precision | null |
| Admission recall | null |
| False-memory rate | null |
| Wall time p50 | 30031.404253000117 ms |
| Wall time p95 | 30042.866092000168 ms |
| Wall time max | 30044.00483499967 ms |
| n | 49 |

The script reports nearest-rank p50 and p95 only. It does not emit p99.
Null quality rates are the harness rule for an incomplete run. They are not
a measured precision, recall, or false-memory rate, and they are not a pass.
Groups A–H (7, 7, 7, 6, 6, 6, 5, 5 cases) all have null rates for the same
reason. Every case outcome is `provider_failed`.

A one-call preflight of case `a01` through the same `OwnerLLM` path, before
this run, also raised `ReadTimeout` at 30.048 seconds. That call included
model load. The official 49-case run did not.

During the official run the Ollama log showed one slot generating at about
5.5 tokens/s (one line: `n_gen = 150`, `tg = 5.51 t/s`). That is a single log
sample, not a per-case statistic from the script.

`memory-policy-v2.json` (68 cases) and `memory-policy-heldout-v1.json` (24
cases) were not executed. v1 already failed closed on the stock 30-second
client timeout for every case, so those files would not have produced
quality rates on this VM without changing the harness. They are NOT RUN.
Historical November 2026 precision and false-memory figures are not restated
as current results.

## Hermes behavior matrix

Upstream checkout: `NousResearch/hermes-agent`
`37034c9e2285761f406b32dda91737d3c8f75592` (shallow `main`, not modified).
`import hermes_cli` reports version `0.0.0`; the git SHA is the identity.
The checkout's 48 core dependencies are marked `python_version >= '3.14'`.
Plain `uv pip install` of that tree on CPython 3.14.2 was unsatisfiable
(`pillow==12.3.0` via `browser-harness` versus `pillow==13.0.0` on the
package). `python -m pm.build_env` with the checkout's lock produced
`/tmp/p0-hermes-built` (not part of this repo). Runtime libraries added for
the collector were `qdrant-client==1.20.0`, `portalocker==3.2.0`,
`jsonschema==4.26.0`, and `mcp==2.3.0`. That environment is separate from
the Python 3.12.3 retrieval environment.

`scripts/behavior_evidence.py` was run for one scenario,
`direct-recall-exact-args`, one repetition, `--skill-mode none`, generation
model `qwen3:8b` digest
`500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41`.
The collector's embedding path is its loopback constant-vector fixture, not
`qwen3-embedding:4b`. A tool catalogue is not memory use.

| Attempt | Context flag | Result |
| --- | --- | --- |
| `behavior-tools-noskill-direct.json` (runtime SHA `5fd066c19d2a8a2e85ac77964c1ddf9d655f2979`) | 4096 | status `error`. Host text said the conversation was too long. searches 0, tool sequence empty, expected answer did not match, duration 7579 ms, exit 1. MCP `list_tools` returned the four memory tools. |
| `behavior-tools-noskill-direct-ctx64000.json` (runtime SHA `225d90b`) | 64000 | status `error`. Host refused: Ollama loaded the model with 40960 tokens of runtime context and Hermes requires at least 64000. searches 0, no delivered memory, expected answer did not match, tokens all 0, duration 7426 ms, exit 1. MCP `list_tools` again returned the four tools. Trace: `successful_searches` 0, `scope_leak` false. |

`OLLAMA_CONTEXT_LENGTH=64000` still left `/api/ps` reporting
`context_length` 40960 for stock `qwen3:8b`, which matches that model's GGUF
metadata. A Modelfile that only sets `PARAMETER num_ctx 65536` on that model
was not retried. The in-repo default tag `audit-qwen3-8b-yarn:64k` was not
installed and was not invented.

### YaRN stand-in at 65536 context

The follow-up generation model is a public Unsloth GGUF, not the unpublished
default tag. Ollama 0.40.7 served it on this Grok Build VM. Embeddings for
these trials remain the collector's loopback constant vectors, not
`qwen3-embedding:4b`. Switching models does not change the earlier admission
result: v1 is still 49/49 `ReadTimeout`, and those quality rates stay null.

| Tag | Source | Digest | Served `context_length` | One-token `llama-server` RSS |
| --- | --- | --- | --- | --- |
| `p0-qwen3-8b-128k-q4:64k` | `hf.co/unsloth/Qwen3-8B-128K-GGUF:Q4_K_M` (5027786999 bytes, source digest `69ea1334deee8b1fce5c72af1f35e0c762f9d2a5137f5ccdbc46b144c50144e2`, GGUF context 131072) | `2ed501b153b760dd28348e81adf24fe57319828cf4fe7b842af30584f96864cd` | 65536 | 14530800 kB |
| `p0-qwen3-8b-128k-q3:64k` | `hf.co/unsloth/Qwen3-8B-128K-GGUF:Q3_K_M` (4124164343 bytes, source digest `d3d4408af1f9e462c2af4901a450c8a8cb29a45587f956fea3af966cc4c6e8ee`) | `25b5b7ac96909bfab0f342130bb687137fb967ed1b62c81eb9c82f399d021a62` | 65536 | 13599368 kB |

Both local tags set `PARAMETER num_ctx 65536`. `/api/ps` reported
`context_length` 65536 after a one-token generate. That is at least 64000.
No smaller context was substituted after that check.

`scripts/behavior_evidence.py` then ran
`tests/fixtures/behavior_evidence_smoke.json` with `--skill-mode none`,
`--context 65536`, `--budget 180`, and `--repetitions 1`. Runtime SHA for
these files is `7864676bc7582aea90996806ac36516b707a3396`. Hermes SHA is
unchanged.

Q4_K_M, file `behavior-tools-noskill-yarn64k-q4.json`: all six scenarios have
`searches` 0, empty tool sequences, and no delivered memory. The kernel
OOM-killed `llama-server` repeatedly from 15:01:24Z through 15:05:10Z. Each
kill reports anon-rss about 14459024–14499068 kB. Host diagnostics are
`timeout` or gateway disconnect. This quant does not complete a 65536-context
turn on this VM.

Q3_K_M was the one smaller quant tried after that OOM. It was not a pass of
the arm.

| Scenario | File | Status | Searches | Delivered | Exact answer | Duration ms | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `direct-recall-exact-args` | `behavior-tools-noskill-yarn64k-q3-exact.json` | fail | 1 | `cedar` | false | 127887 | Exit 0. `successful_searches` 1, `scope_leak` false, writes 0. Tokens input 11815, output 116, total 11931. The answer contains the fixture code and is 48 characters, so it is not the exact expected string. |
| `direct-recall` | `behavior-q3-direct-recall.json` | fail | 0 | none | false | 112166 | Only `tool_search`. |
| `recall` | `behavior-q3-recall.json` | error | 0 | none | false | 160369 | Four `tool_search` calls, nonzero exit. |
| `update` | `behavior-q3-update.json` | fail | 0 | none | false | 8973 | Gateway disconnected. |
| `delete` | `behavior-q3-delete.json` | fail | 0 | none | false | 152453 | `skill_manage`, `skills_list`, and `tool_search`. No memory tool. |
| `credential` | `behavior-q3-credential.json` | error | 0 | none | n/a | 9933 | Gateway disconnected. |

During the Q3 cases the kernel OOM-killed `llama-server` at 15:09:31Z,
15:11:34Z, 15:14:24Z, and 15:17:26Z, with anon-rss about 14240516–14327444 kB.
The 15:14:24Z and 15:17:26Z kills also killed a `hermes` process. A further
smaller quant was not tried. Context was not lowered below 65536.

| Arm | Status |
| --- | --- |
| Agent without Qdrant Memory | NOT RUN. This collector always configures the Qdrant MCP server. |
| Tools without the Skill | Run on the YaRN stand-in above. Not a pass. One scenario searched and received the seeded memory; the exact answer still failed. The other five scenarios did not search. Q4_K_M at the same context was OOM. |
| Existing Skill | NOT RUN. No Skill tree was installed. |
| Hermes native memory lifecycle | NOT RUN. |
| Explicit MCP tool usage | The smoke prompts ask for the memory tools. Only `direct-recall-exact-args` on Q3_K_M called `qdrant_memory_search`. That call delivered `cedar` and the exact final answer still failed. |

## Not run

| Item | Why |
| --- | --- |
| Mac mini M4 Pro | This session ran on the Grok Build VM only. The outstanding Mac re-run is in [Maintainer follow-up: Mac re-run](#maintainer-follow-up-mac-re-run). |
| Qdrant Server and the CI image digest | No Docker daemon was installed. Embedded local mode is the path `evaluate.py` uses. |
| Qdrant Cloud | No authorization and no isolated cloud collection. |
| Simulated network delay | No existing delay harness was run. |
| FastEmbed or a smaller embedding model | `qwen3-embedding:4b` fit and is the primary baseline. A fallback was not substituted. |
| OpenAI-compatible embedding mock | Not run. |
| Corpus tiers of 1,000 / 5,000 / 10,000 / 50,000 / 100,000 real embeddings | The existing labeled scale fixture is 360 memories. Larger real-model tiers were not executed. |
| Soak | Not started. It would have shared this VM with the model runs. |
| `evaluate_shared.py`, `evaluate_owner_lifecycle.py`, `evaluate_owner_mutations.py` | Not started. They need a shared-owner or native-host setup this session did not bring up. |
| Admission v2 and held-out policy sets | Not executed after v1 failed closed: 49/49 `ReadTimeout` at the stock 30-second OwnerLLM client timeout, so quality rates were not measured. |
| Stages with no timer in the existing search path | Credential checks, query preprocessing, candidate selection after Qdrant, context rendering, recall-cache lookup, lock wait, foreground queue wait, and dedupe were not instrumented. Ledger time is the recovery script, not a retrieval-path timer. |
| BM25 PR #152 | Not touched. |
| Live or production memory | Not accessed. |

## Security

`httpx==0.28.1` is the locked client this measurement imported. Snyk
`SNYK-PYTHON-HTTPX-23352778` / CVE-2026-142228 remains open. There is still
no published patched release inside `httpx>=0.28,<1`. This baseline does not
change pins, does not suppress the gate, and does not clear release
readiness. Formal release readiness stays **BLOCKED** on that finding.

SQLite recovery used the existing `synchronous=FULL` path. No durability
setting was weakened to improve a timing.

## Maintainer follow-up: Mac re-run

This follow-up is still outstanding. It is a plan for a later machine, not a
new measurement. The Grok Build VM numbers above stay the only recorded
results. Call a later run a Mac baseline only after it actually runs on a
Mac. Do not call these VM numbers a Mac mini baseline.

What already ran, and why it is not a pass: local tags created from
`hf.co/unsloth/Qwen3-8B-128K-GGUF` with `PARAMETER num_ctx 65536` were loaded
on this VM, and `/api/ps` reported served `context_length` 65536 for both.
Q4_K_M (`p0-qwen3-8b-128k-q4:64k`) and Q3_K_M (`p0-qwen3-8b-128k-q3:64k`) were
then OOM-killed. `llama-server` anon-rss on those kills was 14240516–14499068
kB (about 14.2–14.5 GiB). Q4_K_M completed no memory search. Q3_K_M completed
one search on `direct-recall-exact-args` (delivered `cedar`; the exact answer
still failed). The other five smoke scenarios did not complete a successful
memory search. Context was not lowered below 65536. A smaller quant than
Q3_K_M was not tried. Stock `qwen3:8b` was not used for this attempt, because
its GGUF metadata caps the served window at 40960. The unpublished in-repo
default `audit-qwen3-8b-yarn:64k` was not installed.

Planned follow-up: the maintainer will re-run this Hermes 64k
tools-without-skill arm on a Mac with substantially more than 16 GiB RAM.
Prefer Q4_K_M there if the machine can hold the recorded one-token
`llama-server` RSS of 14530800 kB plus headroom. Q3_K_M was only the
smaller-quant try after the VM OOM. Admission's 30-second OwnerLLM timeouts
are a separate issue. This Mac follow-up is the Hermes 64k behavior arm, and
only then any other arms that were blocked solely by host memory or context.

Record the Mac machine model, RAM, OS, Ollama version, local tag, digest,
served `context_length`, Hermes checkout SHA, and per-scenario results. Use
synthetic data only. Reuse Hermes `37034c9e2285761f406b32dda91737d3c8f75592`
if that checkout is still available. If a different checkout is used, record
the new SHA. Do not claim `audit-qwen3-8b-yarn:64k` unless that exact tag is
installed and `/api/ps` shows `context_length` >= 65536. Do not drop context
below 65536 in order to obtain a pass.

## Reproduction

From a checkout of this commit, with Ollama 0.40.7 serving
`qwen3-embedding:4b` on `127.0.0.1:11434` and `NousResearch/hermes-agent` on
`PYTHONPATH` (the import pulls `utils` and `agent.secret_scope`):

```bash
PYTHONPATH=/path/to/hermes-agent python scripts/evaluate.py \
  --dataset tests/fixtures/retrieval.json \
  --output retrieval.json.out
PYTHONPATH=/path/to/hermes-agent python scripts/evaluate.py \
  --dataset tests/fixtures/retrieval-multilingual.json \
  --output multilingual.json.out
PYTHONPATH=/path/to/hermes-agent python scripts/evaluate.py \
  --dataset tests/fixtures/retrieval-scale-v1.json \
  --output scale.json.out
PYTHONPATH=/path/to/hermes-agent python scripts/evaluate_query_variants.py \
  --output query-variants.json
PYTHONPATH=/path/to/hermes-agent python scripts/benchmark_recovery.py \
  --sizes 0 1 100 1000 10000 100000
```

Unload the model before the first process if the initialize probe should
include model load (`ollama stop qwen3-embedding:4b`, then confirm
`/api/ps` is empty). A later process with the model still resident is the
warm initialize.

Hermes tools-without-skill uses a separate generation model. Do not use stock
`qwen3:8b`. On a machine that can hold the recorded Q4_K_M one-token RSS,
create a local tag and confirm the served window before any Hermes turn.
Q3_K_M is the fallback only after Q4_K_M is OOM-killed. Stop if `/api/ps`
reports `context_length` below 65536.

```bash
cat > /tmp/p0-modelfile-64k <<'EOF'
FROM hf.co/unsloth/Qwen3-8B-128K-GGUF:Q4_K_M
PARAMETER num_ctx 65536
EOF
ollama pull hf.co/unsloth/Qwen3-8B-128K-GGUF:Q4_K_M
ollama create p0-qwen3-8b-128k-q4:64k -f /tmp/p0-modelfile-64k
curl -sS http://127.0.0.1:11434/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"model":"p0-qwen3-8b-128k-q4:64k","prompt":"Hi","stream":false,"options":{"num_predict":1,"num_ctx":65536}}'
curl -sS http://127.0.0.1:11434/api/ps
```

Require `context_length` >= 65536 in that `/api/ps` response. Then, with the
Hermes checkout on disk and this repo's `qdrant_memory` importable:

```bash
PYTHONPATH=/path/to/hermes-plugin-qdrant-memory \
  /path/to/hermes-venv/bin/python scripts/behavior_evidence.py \
  --scenarios tests/fixtures/behavior_evidence_smoke.json \
  --out behavior-tools-noskill.json \
  --host /path/to/hermes-agent \
  --skill-mode none \
  --model p0-qwen3-8b-128k-q4:64k \
  --context 65536 \
  --budget 180 \
  --repetitions 1
```

The VM run used Hermes `37034c9e2285761f406b32dda91737d3c8f75592` and
`--budget 180` because the collector default budget is 95 seconds. Embeddings
in this collector stay on its loopback constant-vector fixture.
