# Security decision: SNYK-PYTHON-HTTPX-23352778 / CVE-2026-142228

> Historical 0.8.1 decision. For read-only historical audits use a separate
> checkout of v0.8.1 with its original checker. No earlier approval is valid
> for the [0.9.0 request](httpx-090-risk.md).

Status: **Runtime release BLOCKED** (rechecked 2026-12-17, Asia/Singapore)

## Advisory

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
upstream pull requests as of this record:

- https://github.com/encode/httpx/pull/3889 (bounded decode / encoding-count limit)
- https://github.com/encode/httpx/pull/3907 (related zstd bound)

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

## Dependency paths in this repository

Runtime dependency acceptance for this advisory is governed by the exported
requirement snapshots (local and quality extras include hashes), not by the
checked-in project `uv.lock`:

| Path | Role | Current pin | Affected? |
| --- | --- | --- | --- |
| `requirements.txt` | PM-exported Runtime pin snapshot; Snyk Open Source scan input (`docs/ci.md`) | `httpx==0.29.0` | Yes |
| `requirements-local.txt` | Hashed local/optional Runtime extras snapshot | `httpx==0.29.0` | Yes |
| `requirements-quality.txt` | Hashed quality/evaluation extras snapshot | `httpx==0.29.0` | Yes |
| `pyproject.toml` / `plugin.yaml` | Declared lower/upper bounds for installs | `httpx>=0.28,<1` | Yes |
| `uv.lock` | Separate project lock used by Hermes verify / local `uv` workflows; **not** the Runtime Snyk scan input | resolved **`0.28.1`** | Yes (older resolution; still in range) |
| Transitive | `qdrant-client`, MCP / `httpx-sse` | pulled with the above | Yes |
| Quality / MCP SDK 2.x | `httpx2==2.18.1` | Separate package; see below | Separate |

Do not read `uv.lock`'s `0.28.1` as evidence that Runtime CI still ships
`0.28.1`. The authoritative Runtime pins for security scanning and hashed
installs are `requirements.txt` / `requirements-local.txt` /
`requirements-quality.txt`, which already name `0.29.0`. That newer pin does
**not** leave the advisory range. The `uv.lock` skew remains a consistency debt
to clear when a fixed httpx release is locked; refreshing it to `0.29.0` alone
would not unblock release.

**Separate quality snapshot:** MCP SDK 2.3.0 declares `httpx2>=2.10.0`.
The former quality pin 2.15.1 was in the affected range of the maintainer's
[GHSA-5r6f-m46c-mphm / CVE-2026-140868](https://github.com/pydantic/httpx2/security/advisories/GHSA-5r6f-m46c-mphm).
The quality snapshot now uses published httpx2 2.18.1 (first fixed: 2.18.0)
and its exact httpcore2 2.18.1 dependency. This changes neither the Runtime's
httpx pin nor the release decision for either decoder advisory. Do not infer
that the two distributions share an advisory or that every optional deployment
uses this quality snapshot.

## Application exposure

Threat model: client-side **availability** DoS when an HTTP peer returns a
decompression bomb. Not credential disclosure and not server RCE. Attack
complexity is high; the peer must control (or MITM) a response this process
decompresses. `Response.iter_bytes(chunk_size=…)` does **not** bound
decompression before materialization.

| Component | File | Exposure notes |
| --- | --- | --- |
| Remote Qdrant Server and Cloud | `qdrant_memory/qdrant_store.py` | The Runtime requests identity encoding and rejects other encodings in a response hook before HTTPX reads the body. The background version check uses the same protected REST client, including when `prefer_grpc` is enabled. Embedded storage does not use this HTTP path; gRPC data operations are unchanged. |
| Shared Client | `qdrant_memory/shared_client.py` | `trust_env=False`, `follow_redirects=False`, loopback only, `Accept-Encoding: identity`, body via bounded `iter_raw()`. **Mitigated** for this CVE on the Owner hop. |
| Remote MCP / events | `qdrant_memory/remote_client.py` | TLS + operator CA, environment proxies and redirects disabled. Requests identity and rejects other encodings before the SDK reads the body. Lifecycle receipt and control JSON use raw reads capped at 8 MiB with a 30-second attempt deadline. The SDK manages its own stream size. |
| Embedding HTTP | `qdrant_memory/embedding.py` | Requests identity and bounds raw JSON. Non-loopback requires TLS. The default client still honors proxy and CA environment settings. |
| Owner LLM HTTP | `qdrant_memory/owner_llm.py` | Requests identity and bounds raw JSON. Environment proxies and redirects disabled. |
| Local model download | `qdrant_memory/local_model.py` | Requests identity encoding, discards redirect bodies, and accepts only identity artifact bytes under the pinned size, SHA-256 and timeout. Encoded final responses fail closed, even from a proxy or CDN. Does not remediate the underlying dependency. |

### Post-hardening evidence

- [PR #223](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/223)
  added the Qdrant REST policy to development main at
  [`34f89d9`](https://github.com/cnkang/hermes-plugin-qdrant-memory/commit/34f89d992a1343dacbda8f3336c5c6c8803c98d3).
  The [transport tests](https://github.com/cnkang/hermes-plugin-qdrant-memory/blob/34f89d992a1343dacbda8f3336c5c6c8803c98d3/tests/standalone/test_qdrant_transport_policy.py)
  verify that unsupported encoding is rejected without reading the body,
  including for the background version check. This is not a general limit on
  the size of uncompressed Qdrant REST responses.
- On that exact commit, the [credentialed GitHub Qdrant Cloud job](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/49949607849/job/153957895465)
  ran the Cloud test: **1 passed, 0 failed**. It exercised normal Cloud REST
  operations with the new policy active. It did not separately test a failed
  encoding response or assert that the background version check completed.
  The separate Scoped Cloud Owner job was skipped. Repeat credentialed
  Cloud validation in GitHub on the exact final 0.8.1 release commit; a
  skipped test or this earlier main build is not release evidence.
- The [authenticated dependency scan on the same commit](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/49949607753/job/153957896545)
  still found **one High finding across two paths** (direct Runtime and
  Qdrant Client, both resolving `httpx==0.29.0`). The guarded requests do not
  remove the affected dependency. Do not assume this development coverage in
  published Runtime 0.7.3.

For Cloud and non-loopback self-hosted Qdrant, use the intended HTTPS
endpoint and keep TLS verification enabled. Use only trusted proxies that honor
`Accept-Encoding: identity`. A proxy or provider that forces compression
causes these guarded requests to fail. Fix the endpoint or proxy configuration;
do not disable the response check or TLS verification to restore access.

### Native host and MCP boundaries

- **Native Hermes:** The plugin's [manifest](../../plugin.yaml) and
  [package](../../pyproject.toml) require standard HTTPX directly and through
  Qdrant Client. Keep Hermes's supported dependency pins; a compatible install
  does not fix an already affected shared dependency. Ordinary Hermes chat and
  tool calls unrelated to memory are outside the plugin. If the plugin asks
  Hermes to [extract a memory](../../qdrant_memory/extraction.py) or uses its
  [inherited embedding facade](../../qdrant_memory/embedding.py), the plugin
  initiates that work and Hermes owns its HTTP transport. The Runtime's
  response checks cannot be assumed to cover those delegated calls.
  The opt-in [Native local extraction route](../configuration.md#opt-in-native-local-extraction)
  in [PR #226](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/226)
  requires plugin-owned embeddings and a literal loopback model endpoint.
  It rejects redirects and encoded model responses and bounds JSON at 4 MiB,
  without falling back to Hermes. It does not change the default route or
  remove standard HTTPX.
- **Standalone MCP:** A [separate venv and profile](../development.md#independent-modern-stdio-mcp-acceptance)
  keep server dependencies out of third-party client processes. The opt-in
  entry point selects HTTPX2 for its owned HTTP embeddings, not for Qdrant
  Client. Do not reuse the host's Python environment for a standalone server:
  `-I` and the version checks alone cannot prove the venv is separate.
  The [published MCP package pin](https://github.com/cnkang/qdrant-memory-mcp/blob/5e76ed098ed99b2e5206c413b65c61e57a792653/pyproject.toml#L5-L14)
  and [Hermes Catalog pin](https://github.com/NousResearch/hermes-agent/blob/8da18dacdb479943254a637e8597a75c5e1ac27b/plugin-catalog/qdrant-memory.yaml)
  still select Runtime 0.7.3, not the guarded development code.
- **Tool traffic:** The four [tool schemas](../../qdrant_memory/tools.py)
  accept bounded strings and reject extra fields. An incoming tool call cannot
  select a URL, proxy, or caller scope. Endpoints come from the operator's
  profile and scope comes from the profile or authenticated grant. Since
  [PR #225](https://github.com/cnkang/hermes-plugin-qdrant-memory/pull/225),
  the local [Shared Client](../../qdrant_memory/shared_client.py) rejects
  unknown tools, missing or unexpected arguments, invalid types and oversized
  strings before opening the loopback connection. The
  [Owner](../../qdrant_memory/shared_service.py) still authenticates the caller
  and independently validates the request before storage or embedding.
  Guarded Qdrant responses with non-identity encoding are rejected before
  reading and are not retried. [Tool errors](../../qdrant_memory/mcp_server.py)
  carry sanitized metadata, not the upstream response body. In-process retries
  for transient failures are bounded, and shared mutations replay by request ID.
  This is not a general cap on MCP wire messages or uncompressed responses.
- Host extensions, external clients and optional third-party downloaders can
  use standard HTTPX without the Runtime response checks. Loopback evaluation
  tools can also decode responses. Do not infer protection of those paths or
  change their dependencies from this mitigation.

## Resolution options

1. **Upgrade to a verified fixed release** — preferred. **Not available yet.**
2. **Upstream-supported mitigation** — keep `Accept-Encoding: identity` and
   bounded raw reads on trusted boundaries. Check proxy and custom CA requirements
   before changing how embedding clients use the environment.
3. **Implementation change** — replace or wrap httpx only if a fixed release
   remains unavailable past a maintainer deadline; high churn, not chosen now.
4. **Time-bounded security exception** — **not recommended now**. An exception
   becomes discussable only after a published fix **or** universal
   identity/`iter_raw` mitigations **and** an explicit expiry tied to the
   upstream release, with maintainer approval naming residual paths.

## Proposed 0.8.1-only risk acceptance (not an approval)

The [0.8.0 decision](https://github.com/cnkang/hermes-plugin-qdrant-memory/blob/v0.8.0/docs/design/httpx-snyk-23352778-decision.md)
expired on 2026-12-20 at 00:00 UTC. Its signature cannot authorize 0.8.1.
The credential changes in 0.8.1 do not change the HTTPX dependency or decoder
exposure. A new signature must bind the exact 0.8.1 evidence below.

This keeps [the existing release block](#decision) in force unless an independently
signed approval is verified for the exact 0.8.1 release commit. The release gate
still does not accept another advisory, version, failed job, or missing report.
The proposal does not alter either authenticated scan or change its red result.
The two Monitor steps are skipped by the existing workflow after their scans
fail; they are not reported as having run. A failed or skipped Snyk Code,
credential check, or required non-Snyk job is not covered.

**What a signer would accept.** The narrowly approved finding is
`SNYK-PYTHON-HTTPX-23352778` for resolved scan dependency `httpx 0.29.0`, High,
only through the exact signed base and optional CPU paths. The default Native
`llm.mode: inherit` path still delegates to Hermes. The Runtime does not control
the response decoder or bound the bodies of HTTP requests owned by the host.
The guarded plugin-owned paths and the opt-in literal-loopback Runtime LLM do
not establish that all Native or MCP traffic is safe. See
[application exposure](#application-exposure) for the actual coverage and
[residual risks](#residual-risks) for the remaining limits. The signer must review
these limits for the exact commit. This acceptance would not clear other
advisories or certify Hermes itself.

**Independent approval.** The proposed verification key is the existing public
SSH signing key registered to the repository maintainer, key ID `1142095`,
fingerprint `SHA256:CKeZuShF2LI6Hx2s6j68oJLiwFZh8dOvioFsryiSCOk`. That registration
does not constitute approval. The maintainer must confirm this key in review
and personally sign the canonical record in SSH namespace
`qdrant-memory-runtime-081-risk`. The approval binds the repository, version,
full commit SHA, this document's digest, single finding, complete paths, scan
artifact digest, the immutable tag ruleset's public snapshot, and both main
run IDs and attempts. The fixed deadline is
**2026-12-23 00:00 UTC**. Do not provide a private key to automation.

**Read-only preflight, then normal publication.**

1. Only on the final protected 0.8.1 main commit, after both real scans and the
   authenticated Cloud run have finished, use the maintainer's authenticated
   GitHub CLI to run the exact-source preflight:
   `python scripts/check_runtime_081_exception.py --prepare CI_RUN_ID CLOUD_RUN_ID > approval.json`.
   This is a proposal, not an authorization; it fails if either receipt or
   the existing release prerequisites other than the covered finding is absent.
   The privileged preflight must see an explicitly empty tag bypass list.
   The version, risk record, lock digests, and signer key come from the exact
   commit's Git objects, not the writable checkout. Read the risk record at
   that commit before signing. Untracked approval and signature files are fine.
   Before signing, check the authenticated Cloud runner logs at this SHA for
   at least one real pass and zero skips, and verify both Hermes Native lanes
   at this exact SHA each ran and passed fresh install and upgrade.
2. Review the public risk record and the exact approval bytes. The maintainer
   signs the file separately and retains the SSH signature output. Verify both
   files together before tagging using
   `python scripts/check_runtime_081_exception.py --preflight approval.json approval.json.sig > tag-annotation.json`.
   This also re-fetches the protected GitHub evidence. A preflight that finishes
   at or after the deadline writes no tag annotation. Neither command creates
   a tag. If the commit or approved run attempt changes, or the evidence or
   signature is unavailable, stop.
3. Only after independent review and successful preflight, the immutable
   annotated release tag can carry that exact envelope. It is a transport for
   the signature, not authorization by itself. Keep main on the approved
   commit until the run finishes. Only the first actual push of the protected
   0.8.1 tag can use this rule. Manual dispatches and re-runs of the tag cannot.
   A failed attempt stays failed; do not move the tag or use a different workflow.
4. The existing protected PyPI environment still needs human approval. The
   workflow revalidates the signed record, original tag object, live evidence,
   GitHub's PyPI environment approval for that publishing run, and exact attested
   artifact bytes immediately before any upload. The read-only runner API may
   hide the bypass list; it checks the signed public ruleset snapshot including
   its modification timestamp and rejects a visible bypass or any snapshot change.
   This is not a fresh proof about a hidden list. GitHub and public PyPI
   verification and the separate Hermes Catalog review are still required.

The approval representation, diagnostics and tests are not an active
exception. Do not create a tag to try this with incomplete evidence.

### Interrupted PyPI publication: read-only verification

PyPI accepts files individually. A failed GitHub run cannot withdraw a wheel
or sdist it already accepted, and a subsequent verification failure does not
show that publishing failed. The repository maintainer owns the incident
check. Once the original tag-push attempt finishes, use a GitHub CLI session
that can read the original workflow and artifact:

```sh
python scripts/check_runtime_081_exception.py --audit-pypi PUBLISH_RUN_ID
```

This command reads the protected tag's **first** publish attempt and its
attested build artifact. It checks the build archive SHA-256 and compares the
exact wheel and sdist filenames, sizes, and SHA-256 digests against public
PyPI metadata. It does not upload, retry an upload, ask for OIDC or a PyPI
approval, change the workflow's result, or authorize another attempt. Use
the original run and artifacts, not locally rebuilt files. The check remains
read-only after the approval expires.

| Result | Maintainer action |
| --- | --- |
| `matching` | Both original files match and are not yanked. Record the read-only result, source run and digests; do not upload again. This does not replace clean-room installation or release acceptance. |
| `partial` | One original file already appears on PyPI. Stop downstream repins and record the visible file. Do not rerun, fill the missing file, move the tag, or reuse this version; consider a separately approved yank or a new reviewed version. |
| `not_observed` | PyPI returned 404 on this check. A late response is possible; confirm again read-only before recording a disposition. This does not restore the write authorization. |
| `conflict` or `inconclusive` | Stop. A file set or digest differs, a file is yanked, or verification evidence is unavailable or invalid. Record the uncertainty and keep downstream work on hold. |

Only `matching` exits successfully. No classification, including a completed
read-only confirmation after an interrupted verification, resets the original
one-time write rules.

## Decision

- Do **not** suppress the Snyk finding or weaken dependency gates to obtain green CI.
- Do **not** claim the Runtime is clear of SNYK-PYTHON-HTTPX-23352778 while
  published httpx remains through `0.29.0`.
- Retain **Runtime release BLOCKED**.

### Unblock criteria

1. A fixed `httpx` release is published on PyPI and confirmed against
   GHSA-f8mw-528c-5fc8 / SNYK-PYTHON-HTTPX-23352778.
2. Pins are updated in the Runtime governing snapshots
   (`requirements.txt`, `requirements-local.txt`, `requirements-quality.txt`)
   and in `pyproject.toml` / `plugin.yaml`. Refresh the separate project
   `uv.lock` to the same fixed httpx so local `uv` / Hermes verify paths do not
   keep resolving the older affected `0.28.1`.
3. Required Snyk Open Source checks clear High findings for the scanned
   requirement files, and `scripts/check_release_gate.py` is green for the
   release SHA.
4. If MCP SDK 2.x `httpx2` remains in the quality/remote matrix, confirm its
   advisory status separately before claiming full release readiness.

Recommended interim engineering (does **not** by itself clear the blocker):

1. Watch encode/httpx for the first release that merges the decoder bounds.
2. Add regressions that Shared Client still forces identity encoding and that
   remote clients keep `trust_env=False` and `follow_redirects=False`.
3. Verify that configured proxies and providers honor identity requests on
   MCP, lifecycle, embedding and Owner LLM paths.
4. Keep the model download’s raw/identity, HTTPS, deadline, and hash checks; other HTTP paths remain independently in scope.

## Residual risks

- Any httpx client that still auto-decodes `Content-Encoding` can be
  memory-exhausted by a hostile or compromised HTTPS peer.
- Sibling CVE-2026-142229 remains until the same upstream fix lands.
- MCP SDK 2.x `httpx2` needs a separate fixed-version confirmation.
- The optional model downloader may fail on a proxy or CDN that does not honor identity encoding. Do not bypass integrity checks to work around it.
- Project `uv.lock` still resolves `0.28.1` while Runtime requirement snapshots
  name `0.29.0`. That skew confuses provenance if `uv.lock` is mistaken for the
  Runtime Snyk input, but neither pin escapes the affected range.

## Release impact

Publishing Runtime, MCP distribution, or Skills packages that depend on an
affected httpx remains **blocked**. No release tag or version bump should ship
on the basis of this record alone.
