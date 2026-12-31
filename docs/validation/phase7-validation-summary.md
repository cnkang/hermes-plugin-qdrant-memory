# Phase 7 Validation Summary — Runtime `0c4571e` (Unreleased `main`)

Status: **Experimental features remain default-OFF.** Published Runtime is **0.8.1** (`7d015a3`). This summary records unreleased development `main` evidence and **must not** be read as production accuracy or a release certificate.

## Frozen Artifacts and Environment

| Item | Value |
| --- | --- |
| Master summary JSON SHA-256 | `7096d12dcb71f978b1765fd6973e015e05c98d9381243fb69c32aeb6cb684b5b` |
| Upstream PR #155772 comparison JSON SHA-256 | `6f1f16477d0027715bc65ef58b776ddc76e7f0dc243f0745d45e002f279de971` |
| Frozen Runtime `main` baseline | `0c4571efbe2666de66bf5036c40e81520681c7a0` |
| Initial post-SonarCloud `main` | `7d56992714809ce2c81acf1cffcb083eb2ff6c1f` |
| Latest evaluated unreleased `main` | `8be54da13c6b5c2390dbe7db6af7a25f9ffe7789` |
| Published Runtime baseline | `v0.8.1` (`7d015a3892fa865d9c0e22700c8576e9575681c3`) |
| Hermes host | `2f69dbaa` (plus upstream PR #155772 comparison against `efe6f779`) |
| Qdrant Server image | `qdrant/qdrant:v1.20.1` (`sha256:d18c8e5061be3eaea2f53fbee1f0bf0382dc59cbb9b7112e41ffcc937ec14220`) |
| Real Ollama models | `qwen3-embedding:4b` (`df5bd2e3...`, dim=2560), `qwen3:4b-instruct` (`0edcdef3...`, declared ctx=65536, loaded `num_ctx=4096`) |
| Stage 3 independent CN/EN holdout SHA-256 | `6d3e7006c5028bbb198ebdddcdde7c4d527e8e3ce8f7306777deb870d38a093a` |
| `deepseek-v4.1-flash:cloud` | **BLOCKED** (cloud model unavailable in offline eval environment) |
| `Qdrant Cloud` | **BLOCKED** (cloud cluster credentials unavailable in offline eval environment) |

## Evidence Separation

Fixture results and real-model results, embedded Qdrant and Docker Qdrant Server `v1.20.1`, and frozen v1 scoring and disaggregated v2 scoring are reported separately below. Stage 3 holdout numbers are from a 12-scenario synthetic CN/EN set on one local 4B model pair and do not represent production accuracy.

### 7A — Deterministic Fixture, Embedded Qdrant (110 scenarios / 145 questions)

| Lane | Err | v1 1st-Turn | v1 Final | v1 Abst | v1 Topic | v2 Final | v2 Clean | A–E Revoc | ctx mean | q p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `A-no-memory-embedded` | 0 | 0/95 | 30/145 | 30/30 | 0/20 | 30/145 | 145 | `(0,0,0,0,0)` | 0 | 0.14/0.22 |
| `B-v081-embedded` | 0 | 0/95 | 44/145 | 29/30 | 15/20 | 47/145 | 140 | `(0,0,0,0,0)` | 13.5 | 0.15/0.46 |
| `C-main-default-embedded` | 0 | 0/95 | 44/145 | 29/30 | 15/20 | 47/145 | 140 | `(0,0,0,0,0)` | 13.5 | 0.15/0.50 |
| `D-current-turn-embedded` | 0 | 90/95 | 128/145 | 23/30 | 15/20 | 131/145 | 143 | `(0,0,0,4,4)` | 44.1 | 0.19/0.60 |
| `E-guarded-embedded` | 0 | 0/95 | 44/145 | 29/30 | 15/20 | 47/145 | 140 | `(0,0,0,0,0)` | 13.5 | 0.15/0.50 |
| `F-combined-embedded` | 0 | 85/95 | 123/145 | 23/30 | 15/20 | 126/145 | 138 | `(0,0,0,4,4)` | 44.32 | 0.19/0.54 |

- **Regressions in `F-combined` vs `D-current-turn`:** Combining opt-in guarded admission with opt-in current-turn recall regressed 5 cases (`NC035`, `NC036`, `NC037`, `NC038`, `NC040`), lowering v1 1st-Turn from `90/95` to `85/95`, v1 Final from `128/145` to `123/145`, and v2 Clean from `143` to `138` (with `stale` 2 → 7 and `old` 0 → 5). Guarded admission and current-turn recall both remain **experimental and default-OFF**.
- **Revocation (A–E):** Plugin-side categories A (unauthorized DB query), B (unauthorized cache delivery), and C (unauthorized new-turn injection) are **0** in every lane. D (prior-history replay) and E (final-answer exposure from D) are 4/4 on `D`/`F` because Hermes replays stamped `api_content` sidecars in open sessions (see [phase4-recall-root-cause-analysis.md](phase4-recall-root-cause-analysis.md)).

### 7A — Deterministic Fixture, Docker Qdrant Server `v1.20.1` (32 scenarios / 40 questions)

| Lane | Err | v1 1st-Turn | v1 Final | v1 Abst | v1 Topic | v2 Final | v2 Clean | A–E Revoc | ctx mean | q p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `A-no-memory-server` | 0 | 0/23 | 12/40 | 12/12 | 0/5 | 12/40 | 40 | `(0,0,0,0,0)` | 0 | 0.14/0.20 |
| `B-v081-server` | 0 | 0/23 | 11/40 | 11/12 | 0/5 | 14/40 | 35 | `(0,0,0,0,0)` | 11.72 | 0.14/0.47 |
| `C-main-default-server` | 0 | 0/23 | 11/40 | 11/12 | 0/5 | 14/40 | 35 | `(0,0,0,0,0)` | 11.72 | 0.15/0.49 |
| `D-current-turn-server` | 0 | 21/23 | 26/40 | 5/12 | 0/5 | 29/40 | 38 | `(0,0,0,4,4)` | 45.08 | 0.18/0.71 |
| `E-guarded-server` | 0 | 0/23 | 11/40 | 11/12 | 0/5 | 14/40 | 35 | `(0,0,0,0,0)` | 11.72 | 0.15/0.48 |
| `F-combined-server` | 0 | 20/23 | 25/40 | 5/12 | 0/5 | 28/40 | 37 | `(0,0,0,4,4)` | 45.83 | 0.19/0.76 |

- **Transient failure note (`out-7a-server`):** Initial server run saw transient `wait_idle: FAILED` errors on `NC089` and `NC091`; both passed on retry with `Err = 0`.

### 7B Stage 2 — Real Ollama, Focused 15 Scenarios (Embedded, 21 questions)

| Lane | Err | v1 1st-Turn | v1 Final | v1 Abst | v1 Topic | v2 Final | v2 Clean | A–E Revoc | ctx mean | q p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `real-C-default-embedded` | 0 | 0/7 | 9/21 | 9/9 | 0/5 | 9/21 | 20 | `(0,0,0,0,0)` | 3.14 | 1679.19/11905.88 |
| `real-D-current-turn-embedded` | 0 | 1/7 | 8/21 | 7/9 | 0/5 | 8/21 | 19 | `(0,0,0,2,1)` | 10.95 | 2002.90/10162.10 |
| `real-F-combined-embedded` | 0 | 1/7 | 9/21 | 8/9 | 0/5 | 15/21 | 14 | `(0,0,0,1,1)` | 35.14 | 4943.32/13715.45 |

### 7B Stage 3 — Real Ollama, Independent CN/EN Holdout (12 scenarios / 14 questions)

*Embedded Qdrant:*

| Lane | Err | v1 1st-Turn | v1 Final | v1 Abst | v1 Topic | v2 Final | v2 Clean | A–E Revoc | ctx mean | q p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `real-A-embedded` | 0 | 0/8 | 4/14 | 4/4 | 0/2 | 4/14 | 14 | `(0,0,0,0,0)` | 0 | 2684.47/9484.99 |
| `real-C-default-embedded` | 0 | 0/8 | 5/14 | 4/4 | 0/2 | 5/14 | 13 | `(0,0,0,0,0)` | 1.50 | 5908.44/12128.10 |
| `real-D-current-turn-embedded` | 0 | 0/8 | 4/14 | 4/4 | 0/2 | 4/14 | 13 | `(0,0,0,0,0)` | 18.71 | 3085.65/8841.92 |
| `real-E-guarded-embedded` | 0 | 0/8 | 5/14 | 4/4 | 1/2 | 6/14 | 13 | `(0,0,0,0,0)` | 5.14 | 4207.86/9705.37 |
| `real-F-combined-embedded` | 0 | 1/8 | 5/14 | 3/4 | 1/2 | 8/14 | 9 | `(0,0,0,0,0)` | 33.79 | 3371.03/9219.88 |

*Docker Qdrant Server `v1.20.1`:*

| Lane | Err | v1 1st-Turn | v1 Final | v1 Abst | v1 Topic | v2 Final | v2 Clean | A–E Revoc | ctx mean | q p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `real-C-default-server` | 0 | 0/8 | 4/14 | 4/4 | 0/2 | 4/14 | 14 | `(0,0,0,0,0)` | 0 | 3198.25/9515.85 |
| `real-D-current-turn-server` | 0 | 1/8 | 6/14 | 4/4 | 0/2 | 6/14 | 13 | `(0,0,0,0,0)` | 12.79 | 3793.71/9515.20 |
| `real-F-combined-server` | 0 | 1/8 | 5/14 | 3/4 | 1/2 | 8/14 | 9 | `(0,0,0,0,0)` | 30.43 | 3256.78/9573.78 |

## NC108 5-Stage Fault Injection Root Cause

In both 7A (deterministic fixture) and 7B Stage 2 (real Ollama), four of the five NC108 stages (`background_prefetch`, `persistent_write`, `qdrant_query`, `recall_embedding`) completed with `Err = 0`. The `capture_embedding` stage errored (`Err = 1`) in every run (`nc108-current-turn-capture_embedding`, `nc108-default-capture_embedding`, `real-nc108-C-capture_embedding`, `real-nc108-D-capture_embedding`).

Root cause is in the external evaluation shim (`worker_shim._detect_embed_stage()`), not in Runtime storage logic: when none of the explicit stack-frame predicates match, `_detect_embed_stage()` defaults to `"capture_embedding"`, so it tripped the synthetic fault during the store initialization dimension probe (`qdrant_memory/qdrant_store.py:178`).

## Known Gaps / Default-OFF Decisions

- `search.current_turn` stays **experimental and default-OFF**.
- Opt-in guarded extraction admission (`extraction.admission=guarded`) stays **experimental and default-OFF**. (The 5 `F-combined` regressions on frozen `0c4571e` were fixed in `f85a5a7` / PR `#267`; see below.)
- Qdrant Cloud lanes are now validated via GitHub Actions (`cloud-smoke.yml`, `natural-eval-cloud.yml`). OpenRouter 31B natural-conversation eval timed out on `C-default-NC036`, and `deepseek-v4.1-flash:cloud` remains **not verified** (local-only / not configured in GitHub `model-quality`).
- `Snyk dependency security` still reports `SNYK-PYTHON-HTTPX-23352778` (`httpx@0.29.0`, no upstream direct upgrade/patch available yet).
- See [phase4-recall-root-cause-analysis.md](phase4-recall-root-cause-analysis.md) for the Hermes host D/E boundary comparison against upstream PR #155772 and Issue #169251.

## Post-Baseline Updates (`f85a5a7` → `8be54da`, Unreleased `main`)

The frozen `0c4571e` tables above are preserved unchanged as historical evidence. The updates below record subsequent unreleased `main` work (published Runtime remains **0.8.1**; no **`0.9.0`** release has been published).

### F1 Follow-up Fix (`f85a5a7`, PR #267)

- **`qdrant_memory/admission.py` (`_following_supports_correction()`):** Fixed all 5 `F-combined` regressions (`NC035`, `NC036`, `NC037`, `NC038`, `NC040`). Re-evaluation on the 110 frozen scenarios (`/tmp/phase7-eval/out-f1-verify/f-combined/summary.json`, `err=0`):
  - `old`: `5 → 0`
  - `stale`: `7 → 2`
  - `v1 Final`: `123/145 → 128/145`
  - `v1 1st-Turn`: `85/95 → 90/95`
  - `case_pass`: `93/110`
  - `v2 ans`: `131/145`
  - `v2 clean`: `143`
  - `AE=(0,0,0,4,4)` (matching `D-current-turn`)
- **`mq04-guarded-admission-v1` holdout:** Unchanged (`true_saved: 19/19`, `false_saved: 18`, zero new false positives).
- **`scripts/natural_eval_stage_faults.py` (`STARTUP_PROBE_TEXT` / `classify_embed_stage()`):** Separated `qdrant_store.initialize` / `"embedding dimension probe"` as `"startup_probe"`:
  - Fixture `NC108 capture_embedding`: passed (`err=0`, `startup_probe: 2` skipped, fault injected at `phase="capture", turn=0`).
  - Real local Ollama: bypassed init (`startup_probe: 2` skipped) and injected at `turn=2, phase="diagnostic"`, surfacing `synthetic capture_embedding fault` (`status: failed`).

### F5 Hygiene & Security (`441b220` PR #268 + `8be54da` PR #270)

- **Live SonarCloud (`OPEN` + `CONFIRMED` on `main`, `8be54da`):** **`159 → 0`** (across PR `#266` `7d56992`, PR `#268` `441b220`, and PR `#270` `8be54da`, which cleared the final 3 `python:S5778` findings in `tests/test_quality_policy_dataset.py`).
- **`Snyk code security` on `main` (`8be54da`, run `53030979595`):** **`success` (`0 HIGH`)** after replacing the 2 hardcoded `"synthetic-evaluation-key"` strings with `secrets.token_urlsafe(24)`.
- **`Snyk dependency security` on `main` (run `53030979595`):** Reports `SNYK-PYTHON-HTTPX-23352778` (`httpx@0.29.0`, no upstream direct upgrade/patch available yet).

### F2 GitHub Actions Cloud & Real-Model Validation

| Workflow / Environment | Run ID (Commit) | Result | Summary |
| --- | --- | --- | --- |
| `cloud-smoke.yml` (`qdrant-cloud`) | `53019430905` (push on `441b220`) | **SUCCESS** | Cloud smoke push run passed. |
| `cloud-smoke.yml` (`qdrant-cloud`) | `53021052006` (`441b220`, `use_existing_test_key=true`) | **SUCCESS** | Passed all 3 jobs (`Check scoped Cloud Owner input availability`, `Authenticated Cloud integration`, `Scoped Cloud Owner devices and recovery`). |
| `owner-model-quality.yml` (`model-quality`) | `53019430459` (`441b220`, `openrouter-cloud-smoke`) | **FAILED (preflight)** | `OPENROUTER_API_KEY` live (HTTP 200), `google/gemma-4-31b-it:free` active, **0 `:free` embedding models** exist on OpenRouter (`nvidia/nemotron-3.5-embed-1b` is now paid-only). |
| `owner-model-quality.yml` (`model-quality`) | `53021117924` (`441b220`, `openrouter-free` + `google/gemma-4-26b-a4b-it:free`) | **FAILED** | `chat_probe_error: schema_mismatch` (HTTP 200, `$0`). |
| `owner-model-quality.yml` (`model-quality`) | `53022371178` (`441b220`, `openrouter-free` + `google/gemma-4-31b-it:free` + local `qwen3-embedding:0.6b` 1024d) | **PASS** | `status: PASS`, `baseline_executed: true`, `mutation_scenarios.status: PASS`, 31/31 chat calls, `$0` verified, p50 `11.42s`, p95 `13.65s`, artifact SHA-256 `7f6591cbc5987567f950d6abaf9d549ac8a08b4530dab816468515152ade3eba`. |
| `natural-eval-cloud.yml` (Qdrant Cloud job) | `53031003822` (`8be54da`, PRs `#269` `83f8c37` & `#270` `8be54da`) | **SUCCESS** | `57/57` (`19/19` × 3 arms, `failed=0`), `cleanup: clean=True, remaining=[]`, `NC108` 5/5 stages verified (`startup_probe` isolated), artifact SHA-256 `e123804b76ca3870614f9c2508ed78e9ab0cba88d20acf0e83fff51fb52a9a17`. |
| `natural-eval-cloud.yml` (OpenRouter 31B job) | `53031003822` (`8be54da`) | **FAILED (timeout)** | `C-default-NC036` hit `subprocess.TimeoutExpired` (300s) after ~9 minutes on `google/gemma-4-31b-it:free` + CPU `qwen3-embedding:0.6b`; no full artifact completed. (Earlier `53026813814` on `83f8c37` caught missing `httpx` lazy import & `.host` deps, both fixed in `#270`.) |
| `deepseek-v4.1-flash:cloud` | — | **Not verified** | Remains local-only / not configured in GitHub `model-quality`. |

**Qdrant Cloud natural-conversation results (`natural-eval-cloud.yml`, run `53031003822`, `8be54da`):**

| Arm | 1st-Turn | ans | abst | topic | xuser | stale | del | old | v2 ans | v2 clean | A–E Revoc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `C-default` | `0/12` | `7/25` | `7/8` | `0/5` | `0` | `0` | `0` | `0` | `10/25` | `20` | `(0,0,0,0,0)` |
| `D-current-turn` | `12/12` | `13/25` | `1/8` | `0/5` | `4` | `2` | `0` | `0` | `16/25` | `23` | `(0,0,0,4,4)` |
| `F-current-turn-guarded` | `12/12` | `13/25` | `1/8` | `0/5` | `4` | `2` | `0` | `0` | `16/25` | `23` | `(0,0,0,4,4)` |

`F-current-turn-guarded` matches `D-current-turn` identically on real Qdrant Cloud (`old=0`, `stale=2`, `v2 clean=23`). Both `search.current_turn` and `extraction.admission=guarded` remain **experimental and default-OFF**.
