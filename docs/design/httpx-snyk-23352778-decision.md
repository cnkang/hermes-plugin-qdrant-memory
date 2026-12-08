# Security decision: SNYK-PYTHON-HTTPX-23352778 / CVE-2026-142228

Status: **Runtime release BLOCKED** (as of 2026-12-08, Asia/Singapore)

## Advisory

| Field | Value |
| --- | --- |
| Snyk ID | SNYK-PYTHON-HTTPX-23352778 |
| CVE | CVE-2026-142228 |
| Title | Data Amplification in httpx content-encoding decoders |
| Severity | High (Snyk CVSS 8.2; NVD secondary 5.9) |
| CWE | CWE-409 |
| Introduced | 2026-12-02 |
| Source | https://security.snyk.io/vuln/SNYK-PYTHON-HTTPX-23352778 |

Affected versions are reported as `[0,]` (all published releases, including
`httpx==0.29.0`). Remediation text: a fix was pushed to upstream `master` but
**not yet published** as a release.

Upstream commits (not in a tagged release yet):

- https://github.com/encode/httpx/commit/0fc84c9883c9131176dcdfde68f6e473d818fb73
  (reject more than five stacked content encodings)
- https://github.com/encode/httpx/commit/f203941f4b43039de99a09f7c84bb5bce787dfc5

Latest published tag remains `0.29.0` (2026-11-26).

## Dependency paths in this repository

| Path | Current pin |
| --- | --- |
| `pyproject.toml` | `httpx>=0.28,<1` |
| `requirements.txt` | `httpx==0.29.0` |
| `requirements-local.txt` | `httpx==0.29.0` |
| MCP SDK 2.x remote path | `httpx2` (separate package; same class of decoder risk until verified fixed) |

Historical validation docs still mention `httpx==0.28.1`; the locked Runtime
inputs already moved to `0.29.0`, which remains in the advisory's affected range.

## Application exposure

The vulnerability requires an HTTP peer that returns compressed (optionally
stacked) `Content-Encoding` bodies which expand far beyond the compressed size.
httpx decompresses a network read fully before applying stream chunk bounds.

Relevant call sites:

| Component | File | Exposure notes |
| --- | --- | --- |
| Shared Client | `qdrant_memory/shared_client.py` | Requests `Accept-Encoding: identity` and reads with `iter_raw()` under a hard byte cap. **Mitigated** for the loopback Owner hop. |
| Remote MCP / events | `qdrant_memory/remote_client.py` | Uses `trust_env=False`, `follow_redirects=False`, TLS to operator-provisioned Owners. Still accepts default content encodings from that Owner. **Residual risk** if the Owner or a compromised TLS peer returns hostile compression. |
| Embedding HTTP | `qdrant_memory/embedding.py` | Client talks to configured embedding endpoints. Loopback Ollama is typical; non-loopback requires TLS. **Residual risk** against a hostile embedding peer. |
| Owner LLM HTTP | `qdrant_memory/owner_llm.py` | `trust_env=False`, `follow_redirects=False`. **Residual risk** against a hostile model endpoint. |
| Local model download | `qdrant_memory/local_model.py` | Uses `follow_redirects=True` and `aiter_bytes`. **Higher residual risk** for untrusted download hosts. |

Shared Client's identity encoding + raw body cap is an upstream-supported style
of mitigation for that one boundary. It does not clear the advisory for the
package as a whole.

## Resolution options

1. **Upgrade to a verified fixed release** — preferred. **Not available yet.**
2. **Upstream-supported mitigation** — keep `Accept-Encoding: identity` and
   bounded raw reads on trusted boundaries; extend the same pattern to remote
   Owner, embedding, and Owner LLM clients where functionally acceptable.
3. **Implementation change** — replace or wrap httpx only if a fixed release
   remains unavailable past a maintainer deadline; high churn, not chosen now.
4. **Time-bounded security exception** — only with explicit maintainer approval,
   naming the advisory, residual paths, expiry, and required mitigations.

## Decision

- Do **not** suppress the Snyk finding or weaken dependency gates to obtain green CI.
- Do **not** claim the Runtime is clear of SNYK-PYTHON-HTTPX-23352778 while
  published httpx remains in `[0,]`.
- Retain **Runtime release BLOCKED** until either:
  - a fixed httpx (and, if used, httpx2) release is published, locked, and
    regression-tested; or
  - the maintainer approves a dated exception that lists residual paths and
    mandatory mitigations.

Recommended interim engineering (does not by itself clear the blocker):

1. Watch encode/httpx for the first release containing the decoder commits.
2. Pin that release in `requirements.txt` / `requirements-local.txt` / lockfiles.
3. Add regressions that Shared Client still forces identity encoding and that
   remote clients keep `trust_env=False` and `follow_redirects=False`.
4. Reassess whether remote/embedding clients should also send
   `Accept-Encoding: identity` without breaking MCP or provider behavior.

## Residual risks

- Any httpx client that still negotiates compression can be memory-exhausted by
  a hostile or compromised HTTPS peer.
- MCP SDK 2.x `httpx2` needs a separate fixed-version confirmation.
- Local model downloads with redirects remain the weakest httpx path.

## Release impact

Publishing Runtime, MCP distribution, or Skills packages that depend on an
affected httpx remains **blocked**. No release tag or version bump should ship
on the basis of this record alone.
