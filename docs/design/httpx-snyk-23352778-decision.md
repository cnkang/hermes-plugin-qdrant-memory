# Security decision: SNYK-PYTHON-HTTPX-23352778 / CVE-2026-142228

Status: **Runtime release BLOCKED** (rechecked 2026-12-16, Asia/Singapore)

The first-party HTTP migration to `httpx2` is complete on this development tree,
but `qdrant-client` (and the optional `local` embedding extra through
`huggingface-hub`) still resolves the affected `httpx` distribution. The
package-level release block remains in force until a fixed `httpx` release or
an official Qdrant Client migration is published and verified.

## Advisories

| Field | Value |
| --- | --- |
| Snyk ID | SNYK-PYTHON-HTTPX-23352778 |
| CVE | CVE-2026-142228 |
| GHSA | GHSA-f8mw-528c-5fc8 |
| Title | Data Amplification in httpx content-encoding decoders |
| Severity | High (Snyk CVSS 8.2; NVD secondary ~5.9) |
| CWE | CWE-409 |
| Introduced | 2026-12-02 |
| Source | https://security.snyk.io/vuln/SNYK-PYTHON-HTTPX-23352778 |
| GitHub Advisory | https://github.com/advisories/GHSA-f8mw-528c-5fc8 |

Affected published versions include **through `httpx==0.29.0`** (Snyk reports
`[0,]`; VulnCheck/cve.now report `<= 0.29.0`). The latest published tag remains
`0.29.0` (2026-11-26) and is still affected.

Snyk remediation text says a fix was pushed to upstream `master` but is **not
yet published**. Independent review found the decoder work still tracked as open
upstream pull requests as of this record (rechecked 2026-12-16):

- https://github.com/encode/httpx/pull/3889 (bounded decode / encoding-count limit; open)
- https://github.com/encode/httpx/pull/3907 (related zstd bound; open)

Do **not** treat “fix on master” or unreleased commits as a shippable upgrade
target. Related commits observed during investigation include
`0fc84c9883c9131176dcdfde68f6e473d818fb73` and
`f203941f4b43039de99a09f7c84bb5bce787dfc5`; they are evidence of upstream work,
not a published fixed release.

**Sibling finding (same package/range, not this Snyk ID):** CVE-2026-142229 /
GHSA-43xr-r7wq-4q5v — unlimited `Content-Encoding` decoder chain. Expect the
same fixed release to clear both. Redirect/`Proxy-Authorization` issues for
**`httpx2`** (for example CVE-2026-140868) are a different package and are out
of scope for this Snyk ID.

## HTTPX2 qualification

Runtime and MCP development now depends on `httpx2>=2.18.1,<3` (and
`mcp>=2.3,<3`). Latest checked releases on 2026-12-16:

| Package | Latest release | Qualification |
| --- | --- | --- |
| `httpx2` | 2.18.1 (2026-12-07) | Required floor `>=2.18.1`; `2.18.0` fixed the 2026-12-04 advisories and `2.18.1` adds Linux TLS parity fixes |
| `httpcore2` | 2.18.1 (2026-12-07) | Locked alongside `httpx2`; installed transitively with a 2.18.1 floor in controlled snapshots |
| `mcp` | 2.3.0 (2026-10-02) | Required range `>=2.3,<3`; uses `httpx2>=2.10.0` and does not require legacy `httpx` |

HTTPX2 advisories checked for the target version:

| Advisory | Issue | Fixed release / status |
| --- | --- | --- |
| GHSA-5r6f-m46c-mphm / CVE-2026-140868 | `Proxy-Authorization` not stripped on cross-origin redirects | Fixed in 2.18.0; 2.18.1 is qualified |
| GHSA-9333-m6rv-gmq9 / CVE-2026-142020 | Unbounded `iter_lines()` / `aiter_lines()` buffering | Fixed by the 2.18.0 line cap; 2.18.1 is qualified |
| GHSA-3w8q-h8jv-vvhw / CVE-2026-132651 | Quadratic WebSocket fragment reassembly | Fixed in 2.18.0; 2.18.1 is qualified |
| GHSA-7mj9-2mp8-4m2p, GHSA-f2fp-rgf2-35cp, GHSA-h4x7-gw46-3wm6, GHSA-pf96-p4fj-6566, GHSA-8xx6-hgc6-gc2m | Prior 2026-08-18 advisory family | Already excluded by the `2.12.0` floor; 2.18.1 is above it |

Local scan on 2026-12-16 with `pip-audit 2.10.1` against the PyPI advisory and
OSV services reported no known vulnerabilities for `httpx2==2.18.1` or the
committed snapshots. The same database did not yet report the 2026-12-02
`httpx` advisories either, so this local result is **not** evidence that the
`httpx` release block is cleared. The authenticated Snyk Open Source scan and
the required CI gates remain authoritative and were not run locally without
organization credentials.

## Dependency paths in this repository

Before this migration, first-party Runtime code imported `httpx` directly and
the MCP extra accepted SDK 1.x/2.x. After the migration:

| Path | Role | Before | After | Affected by HTTPX advisories? |
| --- | --- | --- | --- | --- |
| `pyproject.toml` / `plugin.yaml` | First-party Runtime declaration | `httpx>=0.28,<1`, `mcp>=1.30,<3` | `httpx2>=2.18.1,<3`, `mcp>=2.3,<3` | No first-party `httpx` declaration remains |
| `requirements.txt` | PM-exported Runtime pin snapshot; Snyk Open Source scan input (`docs/ci.md`) | `httpx==0.29.0` | `httpx2==2.18.1`, `httpcore2==2.18.1`, `truststore==0.10.5`; **still `httpx==0.29.0`** transitively | Yes, through `qdrant-client==1.20.1` |
| `requirements-local.txt` | Hashed local/optional Runtime extras snapshot | `httpx==0.29.0` | Adds hashed `httpx2==2.18.1`, `httpcore2==2.18.1`, `truststore==0.10.5`; **still `httpx==0.29.0`** | Yes, through `qdrant-client` and `huggingface-hub`/`fastembed` |
| `requirements-quality.txt` | Hashed quality/evaluation extras snapshot | `httpx==0.29.0`, `httpx2==2.18.1` | Same pins; `mcp==2.3.0`, `httpx2==2.18.1`, `httpcore2==2.18.1` | Yes, through `qdrant-client`; `httpx2` is qualified |
| `uv.lock` | Separate project lock used by Hermes verify / local `uv` workflows; **not** the Runtime Snyk scan input | resolved `httpx==0.28.1`, `mcp==1.30.0`, no `httpx2` | resolved `httpx==0.29.0` (aligned), `httpx2==2.18.1`, `httpcore2==2.18.1`, `mcp==2.3.0`; `httpx-sse` removed | Yes (`httpx` remains via `qdrant-client` and `huggingface-hub`) |

Remaining `httpx` dependency paths from the checked lock and installed
metadata:

- `qdrant-client==1.20.1` declares `httpx[http2]>=0.20.0` (REST transport), plus
  optional `huggingface-hub` and `requests`. It is the source of `httpx` in the
  base Runtime and in all extras; `huggingface-hub==1.33.0` (optional `local`
  extra through `fastembed==0.9.1`) also declares `httpx`. `requests==2.34.2`
  does not depend on `httpx`.
- `mcp==2.3.0` depends on `httpx2>=2.10.0`; it no longer brings `httpx` or
  `httpx-sse`. MCP SDK 1.x production support was removed, so no transitive
  path to `httpx` comes from MCP anymore.

Do not read `uv.lock` as the Runtime Snyk scan input. The authoritative Runtime
pins for security scanning and hashed installs are `requirements.txt`,
`requirements-local.txt` and `requirements-quality.txt`. The lock is aligned
to `httpx==0.29.0` to remove the old 0.28.1/0.29.0 provenance skew, but that
does not escape the advisory range. The separate `requirements-quality.txt`
quality snapshot uses `httpx2==2.18.1`; it does not make the Runtime clear of
the `httpx` advisories while `httpx==0.29.0` remains in the runtime graph.

## First-party inventory and migration result

Classification of every HTTP/MCP source location inspected in this repository:

| Classification | Locations | Status after migration |
| --- | --- | --- |
| FIRST_PARTY_RUNTIME | `qdrant_memory/embedding.py`, `owner_llm.py`, `shared_client.py`, `local_model.py`, `remote_client.py`, `provider.py` | Migrated to `httpx2`; `provider.py` feature-detects `httpx2`; `remote_client.py` uses the SDK 2.x HTTPX2 client only |
| FIRST_PARTY_EVALUATION | `scripts/evaluate.py`, `evaluate_disclosure.py`, `evaluate_final_answers.py`, `evaluate_owner_lifecycle.py`, `evaluate_owner_mutations.py`, `quality_openrouter_http.py`, `smoke_owner_lifecycle.py`, `test_shared_security_docker.py`, `start_quality_ollama.sh`, `soak/*.py` | Migrated to `httpx2`; frozen datasets, scoring contracts, provenance and usage accounting unchanged |
| FIRST_PARTY_TEST | `tests/remote/fixture.py`, `tests/test_*.py`, `tests/standalone/*.py` | Migrated to `httpx2` or `httpx2 as httpx`; `MockTransport`, injected clients and monkeypatch targets now target `httpx2` |
| TRANSITIVE_QDRANT | `qdrant-client==1.20.1` REST client | Official client retained; `build_client` passes its public `headers` and `event_hooks` kwargs to request identity and reject unexpected `Content-Encoding` before legacy decoding (see below) |
| TRANSITIVE_MCP | `mcp==2.3.0` client/server code | Uses `httpx2>=2.10.0`; SDK 1.x compatibility branches in `qdrant_memory/mcp_server.py` and remote transport removed |
| HOST_MANAGED | Hermes host environment (`hermes-agent`) | Host currently pins `mcp==2.3.0`, `httpx2==2.15.1`; resolver conflict recorded below and upstream draft PR prepared |
| OPTIONAL_THIRD_PARTY | `fastembed==0.9.1` / `huggingface-hub==1.33.0` (local extra) | Still declares `httpx`; remains a residual reachable dependency for hashed local installs and model downloads |
| LEGACY_PROTOCOL_TEST_ONLY | Raw stdio JSON-RPC fixture and SDK 2.x legacy/2026-07-28 protocol tests | Protocol compatibility is tested without installing or importing MCP SDK 1.x in the Runtime environment |
| HISTORICAL_RELEASE_ARTIFACT | `docs/releases/0.7.3.md`, `docs/releases/0.7.3.zh-CN.md`, older validation reports | Left unchanged: published 0.7.3 retains its recorded SDK 1.x/2.x range and dependency history |

MCP SDK 1.x removal details:

- Removed the `hasattr(Server, "list_tools")` server-registration branch and the
  SDK 1.x decorator/dual-era argument checks from `qdrant_memory/mcp_server.py`;
  the server uses the MCP SDK 2.x low-level API only.
- Removed `remote_client.http_module()` dynamic HTTPX/HTTPX2 selection and the
  SDK 1.x `McpError`/`ErrorData` compatibility path; remote transport uses the
  SDK 2.x `httpx2` `AsyncClient` and `streamable_http_client`.
- Removed the SDK 1.x matrix lanes; CI now covers qualified SDK 2.x minimum and
  latest endpoints, while `tests/standalone/test_mcp_protocol_compat.py` and
  `tests/standalone/test_remote_gateway.py` exercise legacy `2025-11-25`
  handshakes, modern `2026-07-28` discovery and the four tool contracts over
  real stdio and Streamable HTTP.
- Tool names, schemas, structured errors, scope authorization, credential
  screening, exact-ID semantics, idempotency and durable receipts are unchanged.

## Application exposure

Threat model: client-side **availability** DoS when an HTTP peer returns a
decompression bomb. Not credential disclosure and not server RCE. Attack
complexity is high; the peer must control (or MITM) a response this process
decompresses. `Response.iter_bytes(chunk_size=…)` does **not** bound
decompression before materialization.

| Component | File | Exposure notes after migration |
| --- | --- | --- |
| Shared Client | `qdrant_memory/shared_client.py` | `httpx2`, `trust_env=False`, `follow_redirects=False`, loopback only, `Accept-Encoding: identity`, body via bounded `iter_raw()`. **Mitigated** on the Owner hop. |
| Remote MCP / events | `qdrant_memory/remote_client.py` | `httpx2` with TLS + operator CA, environment proxies and redirects disabled. Requests identity and rejects other encodings before the SDK reads the body. Lifecycle receipt and control JSON use raw reads capped at 8 MiB with a 30-second attempt deadline. The SDK manages its own stream size. |
| Embedding HTTP | `qdrant_memory/embedding.py` | `httpx2`; requests identity and bounds raw JSON. Non-loopback requires TLS. The default `trust_env=True` client still honors proxy and CA environment settings (`HTTPS_PROXY`, `NO_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`). |
| Owner LLM HTTP | `qdrant_memory/owner_llm.py` | `httpx2`; requests identity and bounds raw JSON. Environment proxies, redirects and environment CA overrides are disabled (`trust_env=False`). |
| Local model download | `qdrant_memory/local_model.py` | `httpx2.AsyncClient`; requests identity encoding, discards redirect bodies, requires HTTPS, and accepts only identity artifact bytes under the pinned size, SHA-256 and timeout. Encoded final responses fail closed, even from a proxy or CDN. |
| Qdrant REST (official client) | `qdrant_memory/qdrant_store.py` | `qdrant-client==1.20.1` still uses legacy `httpx`. `build_client` passes official public kwargs `headers={"accept-encoding": "identity"}` (lowercase so qdrant-client's gRPC metadata forwarding remains valid) and `event_hooks={"response": [_reject_encoded_rest_response]}`; the response hook runs before body decoding and fails closed on any non-identity `Content-Encoding`. This is defense in depth using the official client API, not a monkey patch and not a scanner input change. |
| Qdrant embedded | `qdrant_memory/qdrant_store.py` | No HTTP transport is created; local storage does not use `httpx`. |
| Qdrant gRPC | `qdrant-client` | Uses `grpcio`, not `httpx`; still not forced as a way to hide the REST/host dependency. |

Qdrant Client upstream status rechecked 2026-12-16:

- `https://github.com/qdrant/qdrant-client/issues/1403` is open (HTTPX2 migration proposal).
- `https://github.com/qdrant/qdrant-client/pull/1404` is open (hard-switch migration PR; not merged).
- `https://github.com/qdrant/qdrant-client/pull/1699` was closed without merge on 2026-11-18.
- Latest published release is `v1.20.1` (2026-12-11) and still declares `httpx`.

No package metadata edit, scanner exclusion, monkey patch, fork or forced gRPC
switch was introduced. The Qdrant data contract and configuration schema are
unchanged.

## Hermes host dependency conflict

Hermes main and latest checked release still pin:

```toml
mcp==2.3.0
httpx2==2.15.1
```

(The same pins appear in Hermes `optional-dependencies.mcp`,
`optional-dependencies.computer-use` and `dependency-groups.dev`.) The
project's security floor requires `httpx2>=2.18.1` and `mcp>=2.3`, so the
co-resolved host-pin gate reports a conflict. Exact local checks on 2026-12-16:

- Hermes main `fde88fba71` (and fetched `upstream/main` `b692dd169da`):
  `host pin conflict: httpx2: host 'httpx2==2.15.1' ... conflicts with plugin '<3,>=2.18.1'`.
- Declared minimum Hermes `v0.21.5` (`f97608f`): `httpx2==2.7.0` and
  `mcp==2.0.0` conflict with the plugin's `httpx2>=2.18.1` and `mcp>=2.3`
  requirements.
- `uv pip compile` / Hermes PM co-resolution with host pins plus
  `hermes-plugin-qdrant-memory[local,mcp,remote]` fails with
  `No solution found` because the plugin requires `httpx2>=2.18.1,<3` while
  the host pins `httpx2==2.15.1` (2.7.0 on the minimum host). A simulated
  host repin to `httpx2==2.18.1` resolves successfully with `mcp==2.3.0`,
  `httpx2==2.18.1`, `httpcore2==2.18.1`, `httpx==0.29.0` and
  `qdrant-client==1.20.1`.
- A Hermes environment without the `mcp`/`computer-use` extras does not pin
  `httpx2` in its base dependencies; the plugin's base requirement can resolve
  there, but the standard host extras and the host-pin gate remain blocked.

Minimal Hermes upstream change prepared and submitted as a Draft PR (Hermes-only
files `pyproject.toml` and `uv.lock`):

- https://github.com/NousResearch/hermes-agent/pull/170936
  (`fix(deps): bump httpx2 to 2.18.1`, head commit `c0ac1189cba`)

Do not relax this repository's `httpx2>=2.18.1` floor to fit the old host pin.
Do not overwrite a user's Hermes virtual environment or lockfile to work around
the conflict. Runtime 0.8.0 should not be published until a Hermes host release
carrying the repinned `httpx2` (or an equivalent official resolution path) is
available and the host-pin matrix is green.

## Resolution options and decision

1. **Upgrade to a verified fixed release** — preferred for the remaining
   `httpx` block. **Not available yet** (`httpx==0.29.0` remains affected).
2. **Upstream-supported mitigation** — first-party paths now use `httpx2` with
   identity encoding and bounded raw reads; the official Qdrant REST path uses
   public headers/event hooks to request identity and fail closed before legacy
   decoding. This does not remove the installed affected `httpx` package.
3. **Implementation change** — first-party migration is done; no Qdrant Client
   fork or wrapper is introduced.
4. **Time-bounded security exception** — **not recommended now**. No waiver is
   granted by this migration.

Decision:

- Do **not** suppress the Snyk finding or weaken dependency gates to obtain green CI.
- Do **not** claim the Runtime is clear of SNYK-PYTHON-HTTPX-23352778 while
  published `httpx` remains in the dependency graph.
- Retain **Runtime release BLOCKED**.
- Keep first-party code on `httpx2>=2.18.1` and MCP SDK 2.x only.

### Unblock criteria

1. A fixed `httpx` release is published on PyPI and confirmed against
   GHSA-f8mw-528c-5fc8 / SNYK-PYTHON-HTTPX-23352778, or an official Qdrant
   Client release migrates its HTTP stack to `httpx2` and is qualified here.
2. Pins are updated in the Runtime governing snapshots
   (`requirements.txt`, `requirements-local.txt`, `requirements-quality.txt`)
   and in `pyproject.toml` / `plugin.yaml`. Refresh `uv.lock` to the same
   resolved dependency versions.
3. Required Snyk Open Source checks clear High findings for the scanned
   requirement files, and `scripts/check_release_gate.py` is green for the
   release SHA.
4. The Hermes host-pin compatibility matrix is green with a Hermes host whose
   `httpx2` pin satisfies `>=2.18.1` (upstream PR or equivalent release).
5. Confirm the qualified `httpx2` advisory status again on the candidate SHA.

## Residual risks

- Any `httpx` client that still auto-decodes `Content-Encoding` can be
  memory-exhausted by a hostile or compromised HTTPS peer; the first-party
  paths no longer use `httpx`, but `qdrant-client` still installs it and its
  compatibility check requests are outside the main REST response hook.
- Sibling CVE-2026-142229 remains until the same upstream fix lands.
- The `local` extra's `fastembed`/`huggingface-hub` path still resolves `httpx`
  for model downloads; the application-owned model downloader uses `httpx2`.
- The optional model downloader may fail on a proxy or CDN that does not honor
  identity encoding. Do not bypass integrity checks to work around it.
- Hermes host extras pin `httpx2==2.15.1`; without an upstream repin the plugin
  cannot be co-installed in the standard host environment.
- `uv.lock` and Runtime snapshots can skew in shared package versions; the
  Runtime security scan remains governed by the requirement snapshots.

## Release impact

Publishing Runtime, MCP distribution, or Skills packages that depend on an
affected `httpx` remains **blocked**. No release tag, version bump or Python
package publication should ship on the basis of this record alone.
