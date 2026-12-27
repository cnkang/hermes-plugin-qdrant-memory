# Development and local checks

The additive host-independent CLI and MCP interface is documented in
[standalone setup](standalone.md), including its separate profile, operator-secret
resolution, fixed scope and no-Hermes acceptance requirements.

Use the Hermes host and its dependency manager described in the README. From
the host checkout, build the same isolated Ruff environment used by CI:

```bash
cd /path/to/hermes-agent
python -m pm.build_env --out /path/to/hermes-plugin-qdrant-memory/.lint-env \
  --requirement 'ruff==0.15.1'
cd /path/to/hermes-plugin-qdrant-memory
.lint-env/bin/ruff check .
.lint-env/bin/ruff format --check .
git config --local core.hooksPath .githooks
```

The repository pre-commit hook runs both checks on a temporary copy of the Git
index. It checks exactly what will be committed, including partially staged
files. Unstaged corrections cannot hide a staged lint error. A missing Ruff
environment blocks the commit with setup instructions. The hook does not change
source files or install dependencies. Hook installation is local to this clone.
Git does not activate repository hooks automatically. This local setting takes
precedence over a global hooks directory. Teams with existing hooks should chain
the Ruff checks into their existing pre-commit hook instead.

To apply fixes deliberately, run `.lint-env/bin/ruff check --fix .` and
`.lint-env/bin/ruff format .`. Review the changes, then stage them again. Ruff
checks Python errors, import ordering, Python 3.11 modernization and Google-style
English docstrings. CI also checks formatting and
`scripts/check_http_response_policy.py`, which keeps HTTP identity and body-size
limits in `qdrant_memory.http_response`. All modules, classes, functions
and methods have English docstrings. Comments explain durability, authorization
and concurrency decisions where the reason is not obvious from the code.

Run behavior tests with the real host's `scripts/run_tests.sh`, using
`HERMES_PYTHON` to select the plugin test environment. `-j 2 --file-retries 0`
runs independent test files in parallel. For coverage, use `-j 1` with
`--cov=qdrant_memory --cov-report= --cov-append`, then export the combined
coverage database. Concurrent processes must not write one coverage database.
See the README for dependency setup and [validation](validation.md) for evidence.

Use serial file execution for the disposable Server REST/gRPC tests: they restart
their shared test container. Supply `--qdrant-test-url` and `--qdrant-test-container`
after the runner's explicit `--`. The host runner clears arbitrary environment
variables. The required CI host matrix validates the minimum supported release and
the latest stable release. The latest Hermes `main` is a nonblocking early warning.
Each run records the checked-out Hermes SHA.
Linux compatibility runs the Python 3.11 baseline and Windows keeps its native security lane; macOS native jobs are risk-based and run only for native-sensitive changes, with full qualification on main/manual dispatch. See [CI services](ci.md) and [Python 3.15 qualification](python-315.md).

## Independent modern stdio MCP acceptance

The native Hermes provider, ordinary CLI, and existing MCP/remote extras keep
their compatibility metadata and HTTP behavior. The development-only modern stdio
entry point is explicitly selected by a harness in a dedicated virtual
environment. Do not add its newer dependency floors to the Hermes plugin extra.

Build and install the candidate Runtime wheel in a clean virtual environment,
then install the qualified `httpx2==2.18.2` and `mcp==2.3.0`. Initialize a
disposable standalone profile with the existing CLI before starting the server.
The launcher uses the environment's absolute interpreter path, for example:

```text
/path/to/dedicated/venv/bin/python -I -m qdrant_memory.modern_mcp --home /path/to/disposable/profile
```

The entry point checks the isolation and dependency floors before touching
that profile. It reserves stdout for MCP, uses HTTPX2 for standalone HTTP
embeddings, and shares the same tools, scope, writer lease, and recovery code
as the default stdio server. Use a separate profile and storage scope from
active Hermes deployments. Remote and shared Owner routes are not changed.
Qdrant Client still brings legacy HTTPX, so this is not a release-security
waiver or a claim that legacy HTTPX has been removed.

## Hermes verify manifest

`.hermes/environment.json` defines a scoped smoke check for `hermes verify`.
Without the manifest, detection treats this plugin as a FastAPI application. It
would run `uv sync` and a bare `pytest`. That cannot import the host and would
rewrite `uv.lock`.

The manifest runs two repository-contract suites: the CI gate policy and the
dependency-input policy. Both need no Hermes checkout and no Qdrant server. The
bootstrap phase stops with a clear message when `.test-env` is missing.

```bash
hermes verify --json --phase bootstrap --phase test
```

This check is a smoke check. It does not replace the full behavior suite above.
A green result does not certify host behavior, Server persistence or release
readiness.

The current retrieval fixture contains 24 labeled queries. `scripts/evaluate.py`
requires a live embedding service and uses only a temporary collection. For a
separate synthetic ledger recovery/storage measurement with no Qdrant network calls:

```bash
PYTHONPATH=/path/to/hermes-agent .test-env/bin/python scripts/benchmark_recovery.py \
  --sizes 0 1 100 1000 10000 100000
```

This script also uses temporary data. See the [recorded recovery benchmark](recovery-benchmark.md)
for the measured revision, allocation boundaries and retained-history limits.

## Python distribution contents

From a clean checkout, run `python -m build` and
`python scripts/check_distribution_layout.py dist` to check the distribution
file allowlists. The wheel ships the Runtime, Native registration metadata and
licenses. The sdist also includes build metadata, the release description,
local embedding guidance and dependency snapshots. Developer-only tests and
demo assets stay in Git. Packaging CI runs the repository tests against the
installed archives; ordinary Hermes Catalog installs still use the pinned Git
checkout and its normal review and scanning rules.
