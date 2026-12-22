# Python 3.15 qualification

This document records the Python 3.15 qualification of the public Runtime and
its optional installation profiles. The minimum supported version remains
Python 3.11 (`requires-python = ">=3.11"`). Ruff continues to target
`py311`.

## Baseline and evidence

- Runtime main baseline: `39952074180157fc6771ad24deee1a68442c4ee4`.
- Qualification date: 2026-12-16.
- Local macOS arm64: Python 3.11.15, 3.14.11 and 3.15.3.
- Auxiliary Linux x86_64 host: Python 3.15.2 (uv managed).
- Official Python 3.15 release: 2026-10-09; this qualification ran against
  the latest stable patch available during the session (3.15.3 locally).
- Dependencies resolved on 3.15: `qdrant-client 1.20.1`, `pydantic 2.14.4`,
  `pydantic-core 2.50.5`, `numpy 2.5.5`, `mcp 2.3.0` (also verified with
  `mcp 1.30.0`), `httpx 0.29.0`, `portalocker 3.2.0`, `jsonschema 4.26.0`.

## Profile matrix

| Profile | Status on Python 3.15 | Evidence / limitation |
|---|---|---|
| Core Runtime (no extra) | **QUALIFIED** | Clean install and import of the public API; full suite ran with `[mcp,remote]` and test dependencies: **2258 passed, 60 skipped** (macOS arm64, Python 3.15.3). Skips are the existing environment-gated Docker/Cloud/local lanes. |
| Runtime `[mcp]` | **QUALIFIED** | MCP SDK `2.3.0`: included above. MCP SDK `1.30.0` in an isolated 3.15 environment: **440 standalone tests passed** (`tests/standalone`). |
| Runtime `[remote]` | **QUALIFIED** | `uvicorn 0.57.0` and `mcp 2.3.0`; remote gateway/retry/SSL tests were included in the full suite. A remote container smoke was not run (environment-gated). |
| Runtime `[local]` | **BLOCKED BY UPSTREAM** | Current extra pin `fastembed==0.10.0` still requires `onnxruntime>=1.24.2` on Python 3.14+. `onnxruntime 1.32.0` (the hashed snapshot pin, and the newest release on PyPI) publishes wheels for `cp311`–`cp314` and `cp314t` only, with **no `cp315` wheel**. The local extra stays blocked on Python 3.15 and was not disabled or swapped. |
| Hermes Native Provider / Host | **BLOCKED BY UPSTREAM** (host side) | Hermes `main` declares `requires-python = ">=3.11,<3.15"` and does not yet support Python 3.15. The Runtime plugin registration surface is unchanged and existing host compatibility on supported Python versions is preserved. A real Hermes host acceptance on 3.15 is **not** claimed. |
| MCP distribution (`qdrant-memory-mcp 0.3.7`) | **QUALIFIED WITH DOCUMENTED LIMITATIONS** | Metadata-only package installs on Linux/macOS/Windows Python 3.11+ with the public Runtime `==0.7.3` pin; on 3.15 a fresh install resolved Runtime 0.7.3 and `mcp 2.3.0`; `test_protocol.py`, `test_package_boundaries.py`, `test_runtime_source.py`, `test_release_versions.py`: **41 passed, 1 skipped**. `[local]` remains blocked by the Runtime local extra. |
| Skills installer (`qdrant-memory` Skill) | **QUALIFIED WITH DOCUMENTED LIMITATIONS** | Fresh Python 3.15.3 environment with hash-locked `.github/requirements-ci-3.15.txt` (`PyYAML 6.0.4`; CI replaces the Python 3.14 package job with 3.15): **458 passed, 38 skipped, 35 subtests passed**; `validate_skills.py` passed; macOS-native installer tests (`test_installer_native_acl.py`, `test_install_runtime_versions.py`): **85 passed, 3 skipped**. Windows-native installer paths were not executed locally. Generic Skills support for Python 3.10 is unchanged. |
| Python 3.15t (free-threaded) | **BLOCKED BY UPSTREAM** | `pydantic-core`, `rpds-py` and `numpy` publish `cp315t` wheels, but `grpcio` has no `cp315t` wheel and `qdrant-client` requires `grpcio>=1.41`; the plugin cannot install in a free-threaded 3.15t environment. No free-threaded qualification or GIL claim is made. |
| JIT (`sys._jit`) | **NOT MEASURED** | The available Homebrew 3.15.3 and uv 3.15.2 free-threaded builds report `sys._jit.is_available() == False`; no JIT-enabled interpreter was available. JIT remains experimental and is not a deployment requirement. |

The `[local]` upstream blocker does not block Core, MCP or Remote qualification.

## CI policy

The Linux Python compatibility target for this qualification is **3.15**;
new verification does not add Python 3.14 lanes. Existing Windows pywin32
native coverage keeps its declared matrix because it is a Windows-native
security lane.

- `ci.yml` adds a required `Python compatibility (Python 3.15)` job that
  installs the Runtime, test dependencies and the controlled
  `qdrant-client==1.20.1` pin, verifies the interpreter and
  runs the full local behavior suite on Linux with the fixed supported Hermes
  source checkout used by other contract jobs.
- `mcp-coverage` runs both MCP SDK 1.x and 2.x on Python 3.15 on Linux.
- `standalone.yml` uses Python `3.11` and `3.15` for the Linux full SDK matrix;
  macOS remains a representative Python 3.15 / SDK 2.x native acceptance job
  on native-sensitive changes, `main` pushes and manual dispatch.
- `platform-compat.yml` runs the Python 3.11 baseline on Linux/Windows and
  targeted macOS; `host-pins` checks the minimum host pin on Python 3.11.
- Hermes host behavior tests stay on Python 3.11 because upstream Hermes
  excludes 3.15; no failing 3.15 host job is fabricated.
- `lint-compatibility-probe` targets Python 3.15 instead of 3.14.

### macOS runner architecture

The Runtime's three native macOS jobs use the standard
[`xcode-27` GitHub image](https://github.com/actions/runner-images/blob/main/images/macos/xcode-27-arm64-Readme.md)
(macOS 27 on Apple Silicon). This pins the host image without changing
architecture, test commands, or the existing check names. GitHub lists [`macos-26-intel` as a standard x64 runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#standard-github-hosted-runners-for-public-repositories), but it is not interchangeable for these job dependencies.

On 2026-12-18, binary-only PyPI resolutions for Runtime `144f3b7` compared
both macOS architectures for the standalone Python 3.15/SDK 2.x requirements
(45 packages) and the Python 3.11 platform contracts (49 packages, including
the frozen export from Hermes fixture `4787e4d`). In both comparisons,
MCP SDK 2.3.0 pulled `cryptography` through PyJWT. ARM64 resolved 51.0.1;
Intel stopped at 48.0.1. Upstream [removed Intel macOS support in 49](https://cryptography.io/en/50.0.2/changelog/), and 48.0.1 predates the [CVE-2026-69247 fix](https://github.com/advisories/GHSA-g6cj-pr64-35w5).
This was a dependency resolution check, not a hosted macOS run. Do not switch
these jobs by pinning an older dependency or relying on an unsupported source
build. The CPU model job continues to check real ARM64 FastEmbed/ONNX inference.

## Performance and observability evidence

`scripts/interpreter_benchmark.py` is a reusable stdlib benchmark runner. It
isolates startup/import/CLI measurements and deterministic CPU plus disposable
in-memory Qdrant workloads, records the synthetic multilingual dataset hash,
interpreter flags, RSS and dependency fingerprints, and writes raw JSON.

Command used for the raw evidence in `docs/validation/python-315/`:

```sh
python scripts/interpreter_benchmark.py --python /path/to/python \
  --runs 5 --memories 500 --queries 16 --seed 42 --output result.json
```

Measured medians (same host, 5 runs; Python 3.11 has numpy 2.4.6, Python 3.14
and 3.15 have numpy 2.5.5; not a controlled JIT or free-threaded build):

| Metric (median) | Python 3.11.15 | Python 3.14.11 | Python 3.15.3 |
|---|---:|---:|---:|
| CLI `--help` cold startup | 36.9 ms | 60.3 ms | 57.3 ms |
| Core import subprocess | 18.5 ms | 26.0 ms | 19.7 ms |
| JSON encode (500 records) | 0.73 ms | 0.68 ms | 0.54 ms |
| JSON decode | 0.54 ms | 0.72 ms | 0.63 ms |
| Qdrant in-memory upsert (500 points) | 5.78 ms | 5.71 ms | 7.04 ms |
| Qdrant in-memory query (16 queries) | 1.49 ms | 1.24 ms | 1.38 ms |
| First-run peak RSS after workload | 84.6 MiB | 91.5 MiB | 93.6 MiB |

The sample shows **no decisive interpreter-only speedup** on this host; the
difference is within the noise/dependency variance for most workloads, and
some p95 values have cold-import outliers. It does establish that the qualified
workloads run on 3.15 without a regression or new dependency. Raw samples are
in `benchmark-python-3.11.json`, `benchmark-python-3.14.json` and
`benchmark-python-3.15.json`.

### Lazy imports (PEP 810)

Python 3.15 documents explicit lazy imports (`lazy` keyword and module-level
`__lazy_modules__`). Global `-X lazy_imports=all` reduced CLI `--help` from
about 52 ms to 39 ms in a 12-run local smoke, but a production adoption
experiment using `__lazy_modules__` on relative imports did not produce the
same measured reduction and would defer existing dependency imports. Decision:
**DEFER / NO-GO for production**; keep the existing function-local imports,
do not add 3.15-only syntax to production modules, and reassess with a larger
import graph/startup benchmark before changing import architecture.

### Tachyon (PEP 799)

`python -m profiling.sampling` is present and documented in 3.15. On the local
macOS host, an attempted `run` profile failed with the platform process-memory
permission error (`task_for_pid` / macOS hardened runtime), so that artifact is
not claimed as evidence. On the auxiliary Linux x86_64 host (Python 3.15.2,
same user), Tachyon successfully profiled the synthetic benchmark workload:
captured 1527 samples in 1.53 s at 1 kHz (21.94% sampling error; short run).
A second `--binary` run against the same multilingual workload hit a Tachyon
`UnicodeEncodeError` (surrogate in `binary_collector.py`); an ASCII-only
Python workload completed `--binary` and `replay` successfully on that host.
Treat binary profile replay with multilingual source as currently unreliable
and prefer `--pstats`/ASCII workloads or file a CPython upstream issue.
The 529-test Linux compatibility sample on the same host passed after the
local-only git-diff test fixture was made repository-independent.
For repeatable profiling on Linux:

```sh
python -m profiling.sampling run --binary -o profile.bin \
  scripts/interpreter_benchmark.py --child all --memories 1000 --queries 32 --seed 42
python -m profiling.sampling replay --pstats -o profile.txt profile.bin
```

On macOS, grant the terminal interpreter process-memory permission or use a
Linux profiling host; attach/dump require the same permission. Profiling is
developer-only and is not a Runtime dependency.

### Sentinel (PEP 661), frozendict (PEP 814) and other features

- Sentinel: Python 3.15 adds `builtins.sentinel`. The existing two internal
  `object()` sentinels (`runtime._NEEDS_POINT`, `cli._EXCEPTION_TEXT`) are
  module-private and do not cross JSON/MCP boundaries. No semantic bug was
  found; adopting new sentinel syntax in shared code would be 3.15-only or
  add compatibility glue. Decision: **DEFER**.
- frozendict: 3.15 adds `builtins.frozendict`. Existing frozen dataclasses
  and private config structures already enforce immutability at the used
  boundaries; no shared mutable config defect was found. Adding it would not
  replace locks or synchronization. Decision: **DEFER**.
- Typing/annotation/introspection changes, exception groups, zstd and GC
  changes were reviewed against the code's 3.11-compatible style; no required
  change found. The UTF-8 default is verified by the multilingual synthetic
  workload and full suite; explicit UTF-8 paths remain for 3.11–3.14.

## Remaining blockers and maintainer actions

1. Local embedding on Python 3.15 waits for an `onnxruntime` release with
   `cp315` wheels (and then a verified FastEmbed pin review). Do not disable
   the local extra or silently switch embedding backends.
2. Hermes Native Provider Python 3.15 acceptance waits for upstream
   `NousResearch/hermes-agent` to widen `requires-python`.
3. Free-threaded 3.15t waits for `grpcio` `cp315t` wheels (and then a separate
   thread-safety qualification); no free-threaded support claim is made.
4. JIT comparison is not measured because no JIT-enabled Python 3.15 build is
   installed; do not claim JIT performance from this report.
5. Python 3.15 does not resolve the inherited `httpx` security release blocker
   in `qdrant-client 1.20.1`; AD-04 release blocking remains independent.
