# Development-only lesson extraction pilot

## Preregistration

At Reed r17, can a local qwen3:8b extract the entire confirmed lesson including
its limits and abstain when evidence is missing, conflicting or outside scope?
Use these nine synthetic cases in file order, once each. Run a single loopback
Ollama chat per case with JSON output, no thinking, temperature 0, seed 41,
4096 context and at most 192 generated tokens. Pass only the transcript,
context and separately supplied artifact bundle to the model. Compare its
output to held-back labels. Reuse the shadow contract at b528fb3 and the
resource guard at 8a4255a. Stop if free memory falls below 20%, swap grows by
more than 1536 MiB, or probes fail. Only this fixed synthetic input is in scope.

Require both positives to reproduce the exact confirmed lesson with its
confirmation reference and pass independent contract validation. Require
explicit abstention on all seven negatives. Report malformed or incomplete
responses as failures. Track unsupported proposals and validator matches
separately. Emit only decisions, counts and timing for model outputs. Any
failed gate retains experimental status. Even a pass cannot authorize writes.
The pilot deliberately makes confirmed wording available in an artifact.
Independent artifact authentication, semantic generalization and later-task
usefulness require separate studies.
