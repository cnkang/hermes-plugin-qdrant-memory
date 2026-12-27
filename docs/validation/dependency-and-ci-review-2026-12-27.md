# Dependency and CI resource review, 2026-12-27

This review covers core development commit
`ac38e4b255ab0bc848ddadb9c34c90b02c5bb91b` (after Runtime 0.8.1),
`qdrant-memory-mcp` commit `59eaae7` and `skills` commit `f682cfb`.
It does not change a security gate or authorize a release.

## Project-controlled dependencies

| Dependency | Core state | Assessment |
| --- | --- | --- |
| HTTPX | `0.29.0` in the Runtime, local and quality snapshots; `0.28.1` in `uv.lock` | Latest published release is still `0.29.0`. [SNYK-PYTHON-HTTPX-23352778](https://security.snyk.io/vuln/SNYK-PYTHON-HTTPX-23352778) remains open and blocking. |
| HTTPX2 | `2.18.1` in the quality snapshot at the reviewed commit | Upstream advisories [GHSA-wwwj-544w-g5v6](https://github.com/pydantic/httpx2/security/advisories/GHSA-wwwj-544w-g5v6) and [GHSA-h5wf-h55x-73m2](https://github.com/pydantic/httpx2/security/advisories/GHSA-h5wf-h55x-73m2), published 2026-12-24, affect versions through `2.18.1`. The accompanying maintenance change updates HTTPX2 and HTTPCore2 to `2.18.2` and raises the isolated MCP launcher's minimum version. These advisories were absent from the OSV query results used in this review. |
| Qdrant Client | `1.20.1` | Latest is `1.21.0`. It still depends on standard HTTPX. Keep the reviewed client/server pair until a separate qualification. |
| grpcio | `1.86.1` | Fixes [GHSA-7cp4-9h55-9589](https://github.com/grpc/grpc/security/advisories/GHSA-7cp4-9h55-9589). MCP and Skills locks at the reviewed commits still contained `1.84.0` or `1.85.1`. |
| FastEmbed | `0.10.0` | Latest release. Changing it also changes the local embedding pipeline identity. |
| Pillow | `13.0.0` | Latest release. [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) is a medium advisory with no published fix. |

The [main CI run 51012880788](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/51012880788)
failed both Snyk dependency scans on the HTTPX finding. Both scans remain
blocking. The previous release-specific exceptions expired and do not apply to
new commits. See the [HTTPX decision](../design/httpx-snyk-23352778-decision.md).

## Host-controlled dependencies

Hermes 1.0.1, Hermes 1.1.1 and Hermes `main`
`95e707d1a2d73f8624480957e192a7bdb4cb6e5b` lock HTTPX `0.28.1`.
Hermes 1.0.1 also locks HTTPX2 `2.15.1` and grpcio `1.84.0`;
Hermes 1.1.1 and that `main` commit lock HTTPX2 `2.18.1` and grpcio `1.86.0`.
These locks belong to the host. Upgrading the plugin's own snapshots does not
replace an already installed host dependency. Host fixes require an upstream
Hermes change and a new compatibility run.

The MCP repository's DSH next compatibility probe separately audits the
floating DSH host's npm dependencies. Its failures for advisories in that host
are distinct from the audit of the packed DSH Bundle itself.

## Runner resources

GitHub's [hosted runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners),
checked on 2026-12-27, lists `macos-15-intel` and `macos-26-intel` for Intel,
and `macos-latest`, `macos-15`, `macos-26` and `xcode-27` for Apple Silicon.
Core keeps `xcode-27` because the Intel resolution selects an older
cryptography release; see [Python 3.15 qualification](../python-315.md).
A cancelled job is classified as runner capacity only when its annotation says
that GitHub could not acquire a runner. Concurrency cancellations have their
own annotation.
