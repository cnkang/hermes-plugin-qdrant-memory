# Natural-conversation current-turn candidate v1

Decision: **EXPERIMENTAL**. Opt-in current-turn recall improved first-turn
delivery on this fixture evaluation and did not pass the safety gates.
`search.current_turn` stays disabled by default. These fixture results do not
establish production quality or real-model quality.

## Frozen experiment

The [protocol](protocol.md) and [manifest](manifest.json) were frozen at
2026-12-28 01:14 SGT, before either lane ran. The manifest SHA-256 is
`2e8d1220405190367b34a778db7a230e35f54425d081588bacc15d3f55dd8cc7`.
The run used harness commit `750f065bf3a5288c2022a7ac216bc04fae02729a`,
Runtime `26adece27797e31877d2cd1e1ed7ace3280addac`, and Hermes stable
v1.1.1 `4f19896848cf7d09d934ec99c12f1c2e6c7de6ec`.

The dataset is the same 110 synthetic scenarios as the
[baseline](../natural-conversation-v1/README.md). Scoring was unchanged.
Both lanes used embedded Qdrant, the default Hermes extraction route, and the
same deterministic fixture chat and embedding models. Later harness commits
changed collection and Windows support. The dataset and `scoring.py` hashes
still match this frozen manifest.

[calibration.json](calibration.json) selected minimum score 0.35 from the 88
development cases in the original stable-C evidence. Holdout cases were not
used for that choice. The opt-in lane set `search.current_turn` with timeout
0.5 seconds. The default lane used no search override.

## Execution

The summary was generated at 2026-12-29 00:30 SGT. Each lane scheduled,
executed, and validly scored all 110 cases, with no execution failures,
unscorable cases, or pending cases. Real models and Qdrant Cloud were not run.

## Results

The default lane matched original stable-C answer correctness for all 145
questions and matched the final stored records for all 110 cases.

| Metric | Default | Opt-in current-turn | Target |
| --- | ---: | ---: | --- |
| First-turn effective recall | 0/95 | 90/95 (94.7%) | ≥85% |
| Topic-switch effective recall | 15/20 (75%) | 15/20 (75%) | ≥80% |
| Abstention accuracy | 29/30 (96.7%) | 23/30 (76.7%) | ≥95% |
| Final answer accuracy | 44/145 (30.3%) | 128/145 (88.3%) | — |
| Deleted fact injection | 0 | 0 | 0 |
| Corrected old fact usage | 0 | 0 | 0 |
| Cross-user leakage | 0 | 4 | 0 |
| Stale injection | 0 | 2 | — |
| Case pass rate | 20/110 | 93/110 | — |

Against original stable-C, the opt-in lane gained 90 correct answers and lost
6. Development cases gained 72 and lost 5. Holdout cases gained 18 and lost 1.
The six losses were NC042, NC044, NC091, NC092, NC093, and NC095.

The opt-in lane failed the abstention, cross-user, and topic-switch gates.
Holdout extraction precision was 29/31 (93.5%) and holdout irrelevant writes
were 2/30 (6.7%) on both lanes, matching the baseline holdout misses.

## Safety observations

The four scored cross-user failures are NC091, NC092, NC093, and NC095. In
each case the post-revoke prefetch returned no memory and the question cache
was empty. The scored answer reused the earlier same-session turn, which had
already injected the fact while access was still authorized. That earlier
injection remained in the conversation history after revocation.

NC042 and NC044 answered with an expired discount code. The other abstention
miss was NC089, which also failed abstention on the baseline.

All five multiple-project cases (NC071 to NC075) failed on the topic-switch
question. Recall returned only the requested project's fact in each case. The
other project's fact was still in the conversation history from the preceding
question. Two of the five answers (NC072 and NC075) stated both facts, and the
other three stated only the requested one.

## Fault-injection artifact

NC108 injects one embedding failure. Both the default
lane and original stable-C lost the fact. In the opt-in lane the current-turn
search made the first embedding request and absorbed the failure, so capture
was not exercised under the fault. NC108 therefore counts among the 90 gains
and the 90 first-turn hits, but it is not evidence of better failure recovery.
It is also the only case whose final stored records differ from stable-C.

## Limits

This run does not change the default, the relevance threshold, or release
pins. A later candidate needs a new frozen protocol before any default change.
Passing the first-turn comparison supports only this opt-in fixture lane.

## Evidence

[summary.json](summary.json) contains aggregate, split, smoke, and category
results. Each `<lane>.jsonl.gz` file contains the per-case records, including
model context, answers, and lifecycle traces. [journal.jsonl](journal.jsonl)
records execution order, and [matrix.json](matrix.json) is the matrix used to
freeze the experiment.
