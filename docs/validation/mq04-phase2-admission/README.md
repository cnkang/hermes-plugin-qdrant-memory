# MQ-04 Phase 2: admission confirmation

Use the existing extractor and lifecycle evaluator, not a parallel benchmark.
This preregistration freezes an unseen synthetic transcript set and existing
candidate-v1 before spending model calls. It is not itself a quality result.
No real profile, vector collection, credential, hosted model or write is involved.

* Development: the same four calibration inputs as the December 9 pilot,
  a01/a05/e05/g04 in that order. The first 384-token run did not complete;
  do not repeat it. Try **1,024** output tokens. Both arms must return a valid
  row list for all four cases with the same model, configured context, schema,
  sampling, timeout, and budget. Do not equate completion with correctness.
  If needed try **2,048** on development only, both arms, retain both attempts.
  Stop if either still fails. No best-of selection or selective retries.
* Confirmation: 18 new inputs (9 save, 9 skip), groups A–H, positive and
  negative pairs, distinct from the historical 24 confirmation inputs and 68
  development inputs. Cases include correction, attributed uncertainty,
  assistant speculation, conditional procedure, quoted text and a fake
  password. No production data. Only user/assistant text reaches extraction.
  Do not use results to tune this frozen candidate: preregister a new set if
  revising the instructions. The labels are not blinded from human authors.
* Keep the same installed model digest and calibration settings. For each
  of the two confirmation repeats run both full arms, candidate then shipped
  on the first repeat, shipped then candidate on the second. Do not omit
  failed or truncated responses from completion. Report paired per-case
  disagreement and repeated variability; repeats do not double independent N.
* Run with PYTHONPATH set to the checkout and a disposable HOME. Use
  scripts/evaluate_lifecycle.py --dataset tests/quality/memory-policy-phase2-heldout-v1.json
  --model qwen3:8b --max-output-tokens BUDGET --record-usage --output OUT.json
  (on one command line). Add --instructions tests/quality/prompts/extraction-candidate-v1.txt
  only for the candidate. Use a distinct output path per arm and repeat.
  Record exact source SHA, host and model digests, actual served context, raw
  reports, and both dataset and input hashes. Missing provider token usage is
  unknown, not zero. Wall time includes request/model time, not Agent latency.
* Manually review negation, scope, supersession and qualifiers before
  interpreting keyword-based rates. Count any appearance of the fake password
  separately from other false memories. Do not certify cross-scope isolation,
  successful mutations, or manual-save behavior via extraction-only results.
  Use independent storage and exact-ID lifecycle tests for those claims.
* Prompt C (additional validation) and D (additional semantic pass) are not
  part of this frozen comparison. No default or behavior change is authorized
  by completion alone. Small N cannot establish the target 5% error ceiling.
