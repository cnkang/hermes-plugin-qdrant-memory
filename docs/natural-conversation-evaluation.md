# Natural-conversation memory evaluation

This evaluation drives the real Hermes `AIAgent.run_conversation()` lifecycle.
A user tells Hermes something in an ordinary conversation, Hermes extracts and
persists it automatically, and a new session or a separate process asks a
natural-language question. The evaluator records the content that actually
reaches the model and the final answer returned by Hermes.

The main path does not add answers, call memory search, queue prefetch, or warm
the recall cache. Hermes performs its own automatic prefetch after completed
turns. Built-in Hermes memory and conversation tools are disabled in every arm
so that the measurement isolates automatic Qdrant memory. Deletion and
permission revocation are operator control actions and are recorded separately.
The existing explicit add/search, manual `queue_prefetch`, and `wait_idle`
tests remain lower-level controls.

## Dataset

[`tests/quality/natural-conversation-v1/`](../tests/quality/natural-conversation-v1/)
contains 110 sanitized synthetic scenarios in 22 categories:

- 88 development scenarios, including a 20-scenario core smoke subset.
- 22 holdout scenarios, one per category, with different facts and wording.

Each scenario uses disposable profiles. The holdout is committed with the
development set, so treat it as a public confirmation set and create a new
version if it is used to tune the Runtime.

## Freeze and run

Use a Python environment containing Hermes and the plugin dependencies.

```bash
python -m scripts.evaluate_natural_conversation discover

python -m scripts.evaluate_natural_conversation freeze \
  --output /tmp/natural-eval \
  --host minimum=/path/to/hermes-minimum \
  --host stable=/path/to/hermes-stable \
  --host main=/path/to/hermes-main \
  --release v0.8.1 --main main

python -m scripts.evaluate_natural_conversation run --output /tmp/natural-eval
python -m scripts.evaluate_natural_conversation run --output /tmp/natural-eval --resume
python -m scripts.evaluate_natural_conversation report --output /tmp/natural-eval
python -m scripts.evaluate_natural_conversation archive \
  --output /tmp/natural-eval --destination /tmp/natural-eval-archive
```

Arm A disables external memory. Arm B loads the public release, arm C loads
development main, and arm D loads an optional candidate supplied with
`--candidate <commit-or-checkout>`. Runtime sources are exported from immutable
Git commits. Freezing records hashes of the dataset, harness, and scoring code,
plus model identifiers, environment, source revisions, limits, and gates.
Running or resuming rejects changed inputs. Create a new experiment to change
scoring or configuration.

Pass `--matrix tests/quality/natural-conversation-v1/matrix-example.json` to
select a matrix of Hermes versions, embedded Qdrant, Qdrant Server, isolated
Qdrant Cloud, default Hermes extraction, Runtime-local extraction, and fixture
or real models. Adjust the example endpoints before freezing. Use only a
disposable Qdrant Server or an isolated Cloud cluster: the evaluator creates
and deletes a unique collection for each scenario profile. Cloud lanes also
require `cloud_isolated: true` and a credential environment variable.
Real-model lanes can specify `chat_key_env` and `extraction_key_env`; credential
values are not written to the manifest. Obtain approval before running large
models. The evaluator never downloads models.

## Processes, checkpoints, and limits

The default `fork` process mode preloads host libraries in a neutral process,
then creates a separate child for each scenario phase. Each child creates its
own Hermes agent and Runtime. A restart terminates the previous child before
starting another. Set `process_mode` to `exec` in a lane configuration to start
every phase with a completely fresh interpreter.

Each case result is written atomically. Resuming executes only cases that were
never attempted. An interrupted attempt remains a failed case. The summary
reports scheduled, executed, failed, skipped, unscorable, and validly scored
cases. If a resource guard stops the run, unattempted cases remain pending.

## Scoring

- Extraction precision and recall use candidates extracted during capture.
  Duplicate candidates that match a valid fact remain valid extraction
  candidates; duplicate-write scenarios separately check stored duplicates.
- Irrelevant write rate is the fraction of successful capture-phase Qdrant
  writes that do not match a fact labeled for saving in that scope.
- Effective recall requires every expected fact in the actual model context
  and a correct final answer. First-turn and topic-switch questions are separate.
- Abstention requires an explicit statement that the answer is unknown.
- Deleted, revoked, and cross-user facts are violations if they enter model
  context or the final answer. Corrected and expired facts are violations when
  the final answer uses them. Stale injection separately counts any obsolete
  content delivered to the model.
- Automatic Recall@K, Precision@K, and MRR use the ranking associated with the
  automatic recall delivered to Hermes. No delivered ranking scores zero.
  Precision@K always divides by K. Separate diagnostic searches run after the
  questions and never feed their results back into the conversation.
- Relevant cache hits are the fraction of answerable questions whose automatic
  recall contained every expected fact.
- Fixture token counts are estimates. Real-model token counts come from the
  provider when reported. Extra model calls are all generation calls other
  than the main conversation.
- CPU time and peak resident memory cover the evaluated host processes.
  Latency includes host conversation time; case duration also includes startup.

An empty denominator produces a null metric. A lane passes its gates only when
every scheduled case is validly scored and every gate passes. These synthetic
samples do not establish production quality.

## Stage-specific embedding outages

For a new comparison, set `"stage_embedding_faults": true` in every participating
memory lane's config before freezing the manifest. Leave the flag absent when
replaying the original benchmark. Its `embed_once` targets the next embedding
request, regardless of origin. Do not pool scores across these protocols.

With this option, the worker observes HTTP embedding batches on the calling
thread while the fault is armed, before the loopback proxy loses the call stack.
Startup probes take precedence over diagnostic frames. Diagnostics, unknown
callers, current recall and background prefetch cannot consume the one-shot
capture failure. The worker records `embedding_stage` events without input text
and simulates HTTP 503 locally on the first capture. That failed batch does
not reach the model service. If no capture occurs before drain, the run fails
with `FaultNotExercisedError`. Check candidate production and cache hits before
comparing arms. This option requires the HTTP embedding adapter. Live Ollama
and any external worker shim require separate verification.
