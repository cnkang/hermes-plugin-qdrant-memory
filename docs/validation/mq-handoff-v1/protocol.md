# Explicit memory handoff pilot

Freeze this protocol and runner together before generation. Run each lane once,
in A, B, C order, on a single machine with loopback Ollama. Use the same
Python environment. A gets no records, B uses the published 0.7.3 wheel and
C the 66f4c67 checkout. No training, prompt tuning or retries. Each memory
lane writes synthetic explicit decisions, restarts, corrects one and deletes
another by ID, restarts again and runs fresh single-turn requests with full
default search results. Test an inaccessible user separately. A temporary
exception is encoded as qualified text to test its application, not extraction.
The handoff represents roles within one scope, not separate authorized clients.
Check revocation and export separately in the existing integration tests.

Use qwen3:8b with the existing final-answer generation policy and options,
qwen3-embedding:4b and embedded Qdrant. Limit each lane to 12 generations,
60 s HTTP inactivity timeout and 600 s external wall time. Flush each answer.
Keep partial logs and count missing and malformed answers as failures out of
12. Report exact ordered status and values, exact answerable and abstention
subsets, stale code emitted, assertions on unknowns, duplicate writes, foreign
records and unexpected stored facts. Report provider token counts and nearest
rank p50/p95 retrieval and search-through-generation times for completed calls.
Local inference incurs no metered API charges. Electricity is unmeasured.

A descriptive signal requires at least three additional exact successes versus A,
all abstentions correct, no stale answers, duplicates, foreign or unexpected
records, and no lost successes compared with B for C. Even a pass cannot
qualify a production change. This is one synthetic cohort and one model,
with fixed lane order and no independent host or automatic admission claim.
