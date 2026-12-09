# Paired multi-fact retrieval pilot (2026-12-09)

This pilot compares released Runtime **source** `v0.7.3` (`62cf418f3de3ab59dd93989eb5f5c40131317605`) and Runtime main (`04c120349c6875506972cfe5dcc8ca8bb1f88b3d`). It does not attest to the released wheel, a host conversation, or a production deployment. Both lanes use the same evaluator (only the measurement changes in this PR), with the same isolated dependencies and defaults. No production behavior or configuration changes.

| Actual production request: top_k=8 | Released source | Main source |
| --- | ---: | ---: |
| Labeled queries | 15 | 15 |
| Recall@8 (macro over labeled queries) | 97.78% | 97.78% |
| At least one ID matched | 15/15 | 15/15 |
| Multi-fact: at least one ID | 11/11 | 11/11 |
| Multi-fact: every expected ID | 10/11 | 10/11 |
| Multi-fact: mean recall | 96.97% | 96.97% |
| Warm p50 / p95 (ms; n=20) | 66.47 / 71.71 | 67.09 / 71.35 |

Both lanes return the same ranked IDs on all 20 queries, and both miss `orion-language` on query 2 (two of three facts retrieved). This is a retrieval-stage observation, not a model-answer error. The five no-answer cases are separate from the Recall denominator. Their median top score is 0.760 and the maximum is 0.846 on both lanes; these scores do not establish abstention accuracy or justify a threshold. No retries or failures were recorded in the warm series. This was one warm model run per lane, with 20 each of first production, first diagnostic, warm production and warm diagnostic requests (80 requests per lane, not including setup). Absolute latency is descriptive; the model was already resident in both lanes.

The development-only fixture has 30 synthetic facts, 11 multi-fact and 4 single-fact queries with explicit labels, and 5 no-answer queries. Near names, obsolete facts, and platform constraints are intentional distractors. Labels count exact stored IDs, not aliases. The fixture was fixed before scoring and is not an independent held-out set. No user memory, production collection, active Hermes home, or cloud model was used.

## Reproduction

Prerequisites: the Runtime evaluation dependencies (Python 3.14.7, qdrant-client 1.20.0 in this measurement) and an already installed local Ollama model. The host was macOS arm64 on Apple M4 Pro with 24 GiB. Model `qwen3-embedding:4b` digest `df5bd2e3c74cd8d069d21dc038f1b359fcdc9458fce1c99bd43c9eb1518ff907`, dimensions 2560, embedded Qdrant (no HNSW), candidate depth 24. There is no generation, prompt temperature, or seeded resampling in this retrieval lane. The machine results record embedding fingerprint, endpoint class, per-query rankings, sampling and configuration.

From the PR checkout, use the exact evaluator and data for both Runtime targets. The copied percentile helper did not exist in v0.7.3; it supports the evaluator, not the release's search code.

```sh
root=$PWD
py=/absolute/path/to/isolated/python
stage=$(mktemp -d)
mkdir "$stage/r073" "$stage/main" "$stage/home"
git archive 62cf418f3de3ab59dd93989eb5f5c40131317605 | tar -x -C "$stage/r073"
git archive 04c120349c6875506972cfe5dcc8ca8bb1f88b3d | tar -x -C "$stage/main"
for lane in r073 main; do
  cp "$root/scripts/evaluate.py" "$stage/$lane/scripts/evaluate.py"
  cp "$root/qdrant_memory/percentiles.py" "$stage/$lane/qdrant_memory/percentiles.py"
  env -i PATH=/usr/bin:/bin HOME="$stage/home" LANG=en_US.UTF-8 \
    "$py" "$stage/$lane/scripts/evaluate.py" \
    --embedding-url http://127.0.0.1:11434 \
    --dataset "$root/tests/fixtures/retrieval-multifact-pilot-v1.json" \
    --output "$stage/$lane.json"
done
```

Compare `released-source.json` and `main-source.json`. Fixture SHA-256: `dafe7949f1db9f19ecb5c313db496a2a41f7cdcfb9111a583bb5b23c82aea138`; evaluator SHA-256: `7a4d634e9db0ca4a4cb63e5c9dbfee15daa1167e0f3bec6de13754fec1af249c`.

Next: freeze an independent larger corpus and confirm the missing-fact pattern there. Test no-answer using the host's final answer (without inferring abstention from dense top scores). Use separate evidence for mutation/restart and actual model context delivery.
