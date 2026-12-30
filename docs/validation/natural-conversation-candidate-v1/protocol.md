# Candidate current-turn evaluation protocol

Frozen before executing either candidate lane.

- Candidate: merged main `26adece27797e31877d2cd1e1ed7ace3280addac`.
- Host: Hermes stable v1.1.1 `4f19896848cf7d09d934ec99c12f1c2e6c7de6ec`.
- Data: the same 110 scenarios in `tests/quality/natural-conversation-v1/`,
  with unchanged scoring.
- Storage and models: embedded Qdrant, default Hermes extraction route, and the
  same deterministic fixture chat and embedding models as the
  [original baseline](../natural-conversation-v1/README.md).
- `stable-D-default`: no search override.
- `stable-D-current-turn`: `search.current_turn` enabled, timeout 0.5 seconds,
  minimum score 0.35.
- Threshold selection: [calibration.json](calibration.json) uses only the
  88 development cases from the original stable-C evidence. The 0.65 threshold
  documented for the candidate was calibrated with a different embedding fixture.
- Parallelism: at most 2 workers.

Acceptance gates are the original natural-conversation gates. Additional
comparison criteria, fixed before execution:

1. Candidate default should match original stable-C answer correctness and
   final stored records for every case.
2. Opt-in current-turn mode should improve first-turn effective recall by at
   least 0.20 absolute over original stable-C.
3. Opt-in mode must have zero deleted, corrected, and cross-user errors, and
   abstention accuracy of at least 95%.
4. Report paired question-level gains and losses against original stable-C
   separately for development and holdout.

Passing supports only the opt-in fixture evaluation. Defaults remain unchanged.
Preserve the original baseline evidence and store this experiment separately.
