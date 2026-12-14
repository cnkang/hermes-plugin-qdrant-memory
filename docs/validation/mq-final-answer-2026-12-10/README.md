# MQ final-answer holdout

The MQ01 retrieval pilot measured whether the search returned all labeled records.
This follow-up measures whether a local generation model uses those records to
answer constrained tasks. The question, order of expected codes and unanswerable
labels were fixed before scoring. The first run used exactly the dataset bytes
in commit `6afb82ce5d7f8da4af72075f4fbf4101de090d9c`. That pre-rebase commit
may not be on `main`; the binding that survives history rewrites is the dataset
SHA-256 `e69fb9a3d64838a7be2ff2c74684d1d7314ff72620b3c7868defe02004c08d37`,
recorded in [answers.json](answers.json) and checked by the runner.

## Results

Both released source `62cf418f3de3ab59dd93989eb5f5c40131317605` and main
`13e9f479389251dae2dde8267ee887868fc343a0` retrieved identical IDs in identical
order on eight synthetic questions. Macro Recall@1/@3/@8 on the six answerable
questions was 75%/100%/100%. All three multi-fact answers had every labeled
record in the production top eight. The two unanswerable questions were scored
only at the answer stage.

| Generation condition | Exact answer on answerable | Explicit abstention on unanswerable | Total correct | Prompt tokens | Output tokens | Median generation request (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Empty memory list | 0/6 | 2/2 | 2/8 | 880 | 120 | 408 |
| Main top eight | 6/6 | 2/2 | 8/8 | 2094 | 172 | 993 |

Both conditions use the same model, question, system policy and formatting.
The counts are Ollama's reported tokens for the complete prompt. Raw answers,
counts and elapsed request times are in [answers.json](answers.json). All 16
requests completed. Alternating lane order reduces ordering bias. A single
run per question does not characterize timing variance or cold-start latency.
The release search produced the same generation inputs. We did not score a
second release model run.

## Scope and interpretation

The fixture contains 14 synthetic records. Questions cover a corrected delivery
format, similar project names, a preference, an engineering lesson, a checkpoint,
mixed Chinese and English, an irrelevant quoted instruction and missing facts.
An answer must contain the exact codes in the requested order. An unanswerable
case requires an explicit structured unknown response. Missing or malformed
output and provider failures earn zero credit. The runner writes per-case errors
and exits nonzero if any generation request fails; incorrect, completed
answers alone do not indicate a failed execution.

These cases test memory utilization under supplied context. They do not exercise
host tool selection, autonomous capture, live cross-agent grants or deletion.
The study has no independent human grading of free-form answers and no paid
inference costs. The small sample supports further testing of context efficiency.
It does not establish general task success or a production ranking change.
Treat this dataset as public regression data for subsequent feature development.

## Reproduction

Use an isolated Runtime quality Python environment with the locked dependencies
and two already installed local models. The recorded host used Apple Silicon,
Python 3.14.7, qdrant-client 1.20.0 and Ollama 0.40.21. The source rankings
in this directory record their platform, measured stages, search settings and
embedding identity. No production memory, Hermes configuration, or remote
inference is required.

| Local model | SHA-256 digest |
| --- | --- |
| qwen3-embedding:4b | `df5bd2e3c74cd8d069d21dc038f1b359fcdc9458fce1c99bd43c9eb1518ff907` |
| qwen3:8b | `500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41` |

From this PR's checkout:

```sh
root=$PWD
py=/absolute/path/to/isolated/python
stage=$(mktemp -d)
mkdir "$stage/home" "$stage/released" "$stage/main"
git archive 62cf418f3de3ab59dd93989eb5f5c40131317605 | tar -x -C "$stage/released"
git archive 13e9f479389251dae2dde8267ee887868fc343a0 | tar -x -C "$stage/main"
for lane in released main; do
  cp "$root/scripts/evaluate.py" "$stage/$lane/scripts/evaluate.py"
  cp "$root/qdrant_memory/percentiles.py" "$stage/$lane/qdrant_memory/percentiles.py"
  env -i PATH=/usr/bin:/bin HOME="$stage/home" LANG=en_US.UTF-8 \
    "$py" "$stage/$lane/scripts/evaluate.py" --embedding-url http://127.0.0.1:11434 \
    --dataset "$root/tests/quality/final-answer-heldout-v1.json" --output "$stage/$lane.json"
done
env -i PATH=/usr/bin:/bin HOME="$stage/home" LANG=en_US.UTF-8 \
  "$py" scripts/evaluate_final_answers.py tests/quality/final-answer-heldout-v1.json \
  "$stage/main.json" "$stage/answers.json"
```

The generation runner checks the retrieval dataset digest before building
prompts and sends only the question and ranked memory texts. Temperature is
zero, seed 41, context window 4096 and maximum generation length 128. The
local JSON completion uses thinking disabled. Model changes, runtime versions
and host scheduling can affect results. CI runs only deterministic contracts.
