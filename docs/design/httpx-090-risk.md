# Runtime 0.9.0 HTTPX decision request

Pending independent signature. Only the first protected push of v0.9.0 in
cnkang/hermes-plugin-qdrant-memory is eligible. The deadline is **2027-01-04
12:00 UTC**, exclusive. Proposal preparation and signed preflight must both
finish before 11:00 UTC that day. Tag immediately after rechecking the
preflight. Allow for runner queues, builds and human review before proceeding.
The final pre-upload check refuses to start the
publisher at or after 11:40 UTC that day. The entire signed PyPI job is
limited to 15 minutes, leaving at least five minutes for cancellation.
A runner deadline cannot revoke a request already accepted by PyPI or
guarantee when the public index updates. Audit any uncertain outcome before
taking further action. No earlier decision, downstream
distribution, rerun, manual dispatch or other advisory is covered.

## Exposure and limits

The [main scan](https://github.com/cnkang/hermes-plugin-qdrant-memory/actions/runs/53125405532/job/164509807384)
at 4cb4433fba1db976147848bbcab05d72bd554052 reported only
[SNYK-PYTHON-HTTPX-23352778](https://security.snyk.io/vuln/SNYK-PYTHON-HTTPX-23352778)
(CVE-2026-142228, High, httpx 0.29.0) on both inputs, two base and six
optional CPU paths. This is planning evidence. The final protected commit,
both actual run IDs and attempts, manifest hashes, full dependency path
digests, risk document and tag ruleset snapshot must match the signed proposal.
Reject unexpected paths or changes. The scanner inputs resolve HTTPX directly
and through Qdrant Client, with additional local model dependencies through
FastEmbed and Hugging Face Hub. The separate uv.lock still resolves 0.28.1.
MCP SDK 1.x can also import HTTPX. SDK 2.x and opt-in HTTPX2 transports
do not remove Qdrant Client's dependency. The signature only covers the
specified 0.29.0 finding in the two scanned manifests.

A malicious or compromised peer can exhaust memory during transparent
decompression. At candidate 02ab77ac329a020b0c0ccbc580e175e59afc9cb3
the Runtime checks content encoding before decoding Qdrant REST responses
including version checks. It bounds identity-only JSON for embeddings
(32 MiB), Owner LLM (4 MiB), shared and event clients (8 MiB). Local model
downloads enforce identity, pinned sizes and hashes. These controls do not
bound all uncompressed Qdrant responses or SDK streams. Native inherited
extraction and inherited embeddings use Hermes-owned transports. Only use
trusted providers and proxies, verified TLS and process memory limits.
Prefer the guarded literal-loopback local extraction route with plugin-owned
embeddings where delegation risk is unacceptable. Keep the defaults unchanged.

## Before any tag

Check [PyPI](https://pypi.org/project/httpx/) and the advisory before signing
and uploading. Stop if a compatible fix is published, the exposure changes,
or another required gate fails. Re-lock and rescan a fixed release promptly.
Review both raw scan logs, authenticated Cloud with real passes and no skips
in that test, packaging, and fresh and upgrade results for all required Native
lanes at the final SHA. The existing latest-main canary remains nonblocking
in ordinary CI. This one-finding verifier checks the complete job conclusion
set and does not excuse another recorded failure. Confirm the release commit and uncompromised signing
key independently. Proposed GitHub signing key 1142095 has fingerprint
`SHA256:CKeZuShF2LI6Hx2s6j68oJLiwFZh8dOvioFsryiSCOk`.
Registration does not grant approval.

From a clean checkout of that protected main commit, use a private temporary
directory for the following files. Set CI_RUN_ID and CLOUD_RUN_ID to its
completed push runs. The maintainer alone signs the reviewed canonical bytes
using their own local signing key. Never send that key to automation.

```sh
set -eu
umask 077
work=$(mktemp -d)
python scripts/check_runtime_090_exception.py --prepare "$CI_RUN_ID" "$CLOUD_RUN_ID" > "$work/approval.json"
cat "$work/approval.json"
```

After independent review and approval only, in the same shell:

```sh
ssh-keygen -Y sign -f "$SIGNING_KEY" -n qdrant-memory-runtime-090-risk "$work/approval.json"
python scripts/check_runtime_090_exception.py --preflight "$work/approval.json" "$work/approval.json.sig" > "$work/tag-annotation.json"
```

Only the verified envelope can accompany the immutable annotated tag. The
protected PyPI environment still requires separate maintainer approval.
Verify public bytes, installation, upgrades and recovery before any repin.
For a publication interruption, check the original run with
`python scripts/check_runtime_090_exception.py --audit-pypi PUBLISH_RUN_ID`
before considering recovery. Never move the tag or blindly retry an upload.

## Recovery

If a provider causes memory pressure, isolate the endpoint and pause writers
and distribution. Preserve pending operations and consistent backups of
configuration, ledger and collections. Restore a tested compatible snapshot
and reconcile subsequent writes. Downgrading to 0.8.1 does not fix HTTPX.
Monitor upstream releases daily until the dependency is fixed and validate
the same protected routes again. No permanent ignore is authorized.
