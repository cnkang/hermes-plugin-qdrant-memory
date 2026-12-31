# Configuration

This guide describes published Runtime 0.8.1. Native Hermes use requires Hermes
1.0.1 or later. Opt-in `llm.mode: runtime-local` was published in Runtime 0.8.0;
Runtime 0.8.1 added its profile-scoped credential. Development changes on `main`
are listed in the [changelog](../CHANGELOG.md#unreleased).

Runtime 0.2.1 preserves configuration, schema-v1, deterministic IDs and embedding
fingerprints. Explicit CLI/MCP/Hermes add deduplicates canonical text within scope
without LLM adjudication. Similarity settings continue to govern automatic
Hermes extraction only. Upgrades must retain the same profile, collection and
embedding pipeline. Incompatible dimensions/fingerprints fail closed.

Runtime 0.5.0 adds a breaking transport requirement. A non-loopback
HTTP embedding URL, including a container service name or LAN address, is rejected.
Before upgrade, configure a trusted TLS proxy and use its HTTPS URL. For a service
on the same host, a loopback HTTP URL is also supported. Keep the embedding model
and dimensions unchanged. Do not disable certificate checks.

The additive host-independent CLI and MCP interface is documented in
[standalone setup](standalone.md), including its separate profile, operator-secret
resolution, fixed scope and no-Hermes acceptance requirements.

The active profile's `qdrant-memory.json` holds behavior configuration. Its `.env`
holds secrets. The plugin never reads `mem0.json` at runtime. Missing settings
take the defaults declared in `qdrant_memory/config.py`. The plugin keeps unknown
fields for forward compatibility.

During `hermes memory setup`, the wizard resolves `QDRANT_URL` and `QDRANT_API_KEY`
through Hermes's active profile secret scope. Each nonempty setting skips its corresponding
prompt. The wizard still requests missing settings. The wizard reports variable
names only.
An existing environment URL supersedes a previously saved explicit URL. Setup saves
`url_env` and `api_key_env` references, without copying environment values or credentials.
Endpoint and HTTPS transport checks still apply. Any non-loopback embedding
endpoint must use HTTPS, with or without a credential. Loopback HTTP
remains supported. Deployment mode remains a user choice.

Server and Cloud REST responses must be uncompressed, including the read-only
version check used with `prefer_grpc`. Ensure any proxy serving the Qdrant REST
endpoint honors `Accept-Encoding: identity`. Embedded storage and gRPC data
operations are unchanged.

```json
{
  "schema_version": 1,
  "scope": {"user_id": "hermes-user", "agent_id": "hermes"},
  "qdrant": {
    "mode": "cloud", "collection": "hermes_qdrant_memory",
    "url_env": "QDRANT_URL", "api_key_env": "QDRANT_API_KEY",
    "timeout_seconds": 5, "prefer_grpc": false
  },
  "llm": {"mode": "inherit", "task": "qdrant_memory_extraction"},
  "embedding": {
    "mode": "plugin", "provider": "ollama", "model": "qwen3-embedding:4b",
    "base_url": "http://127.0.0.1:11434", "dimensions": 2560,
    "distance": "Cosine", "batch_size": 32, "timeout_seconds": 30
  },
  "search": {"mode": "dense", "top_k": 8, "candidate_k": 24,
    "min_score": null, "hnsw_ef": 128, "exact": false, "rerank": false},
  "dedupe": {"similarity_review_threshold": 0.92, "high_similarity_threshold": 0.97},
  "write": {"batch_size": 64, "max_attempts": 5,
    "backoff_base_seconds": 0.5, "backoff_max_seconds": 30,
    "shutdown_timeout_seconds": 5},
  "limits": {"max_text_bytes": 65536, "max_metadata_bytes": 32768,
    "max_payload_bytes": 131072, "oversize_policy": "reject"}
}
```

Embedded mode uses `$HERMES_HOME/qdrant-memory/qdrant`, unless `qdrant.path` is
explicit. Relative paths resolve against the active profile home, and canonical
storage paths determine the ledger namespace independently of the working directory.
Server mode defaults to `http://127.0.0.1:6333`. Cloud requires HTTPS
and a Database API key. Explicit `qdrant.url/api_key` wins over scoped environment
values. Secrets in JSON are a compatibility option, and setup saves remove them.

OpenAI-compatible embedding configuration uses `provider: openai-compatible`,
`api_key_env: EMBEDDING_API_KEY`, and `send_dimensions: false` by default. A
base URL can end in `/v1`. The adapter avoids duplicating that segment.
`document_instruction` and `query_instruction` are optional explicit prefixes.
The fingerprint includes both prefixes along with provider, model, endpoint,
dimension, metric, dimension-sending policy and normalization version.

An embedding `mode: inherit` requires a non-empty `inherit_fallback` object. The
fallback accepts provider, model, base_url and dimensions. Fields that you omit
take the plugin defaults: Ollama, `qwen3-embedding:4b`, 2560 dimensions and the
loopback endpoint. Until a compatible Hermes facade exists, the plugin
uses the fallback. Different dimensions, metrics or fingerprints require a new
collection and explicit migration. The plugin never changes a live vector schema.

LLM `mode: task` uses `auxiliary.qdrant_memory_extraction` from Hermes config.
LLM `mode: override` accepts provider/model and traverses Hermes's operator trust
gate. These Hermes-routed modes retain host-owned credentials and fallback routing.

`high_similarity_threshold` and `time_decay_half_life_days` reserve future ranking
policy. They do not skip relation adjudication or delete old facts. Similarity at
or above the review threshold triggers factual relation classification even at
very high similarity. `min_score` is unset until calibrated against real data.
Optional `search.current_turn` enables bounded recall for the current question;
see [current-turn recall](current-turn-recall.md). It is **experimental and
disabled by default**. Optional guarded extraction admission is likewise
**experimental and disabled by default** (see the
[Phase 7 validation summary](validation/phase7-validation-summary.md)).

On unreleased `main`, Hermes Dashboard provides a configuration panel for
directory and wheel installations with embedding-change protection (refusing
silent overwrites of existing embedding settings), and `recall_status()`
reports the number of memories injected by the latest recall for the host
recall indicator.

## Minimal deployment examples

The plugin merges defaults recursively, so embedded mode needs only the settings you change:

```json
{
  "qdrant": {"mode": "embedded"},
  "scope": {"user_id": "your-user-id", "agent_id": "hermes"}
}
```

For an existing self-hosted server:

```json
{
  "qdrant": {
    "mode": "server",
    "url": "https://qdrant.example.com",
    "collection": "hermes_qdrant_memory"
  }
}
```

For OpenAI-compatible embeddings, replace the endpoint/model/dimension placeholders
with the service's actual pipeline contract. The example dimension is illustrative:

```json
{
  "embedding": {
    "mode": "plugin",
    "provider": "openai-compatible",
    "model": "your-embedding-model",
    "base_url": "https://embedding.example.com/v1",
    "dimensions": 1024,
    "api_key_env": "EMBEDDING_API_KEY",
    "send_dimensions": false
  }
}
```

Supply EMBEDDING_API_KEY through Hermes's profile secret handling. Enable
`send_dimensions` only when that API/model supports the parameter. Startup checks
the returned dimension and fingerprint. A changed model with the same dimensions
still requires a compatible new collection.

The Runtime's HTTP embedding adapter accepts up to 32 MiB of uncompressed
JSON per batch. If an embedding response is too large, reduce
`embedding.batch_size`. The standalone Owner LLM adapter accepts up to 4 MiB
per completion. Both request identity encoding; configure providers and
intermediaries not to compress these responses. These limits do not apply
to Hermes-owned HTTP clients.

LLM routing is independent of embedding:

```json
{"llm": {"mode": "task", "task": "qdrant_memory_extraction"}}
```

Configure the registered task using Hermes auxiliary-model setup. For an explicit
operator-authorized provider/model selection:

```json
{"llm": {"mode": "override", "provider": "your-provider", "model": "your-model"}}
```

The extraction call has a bounded output budget. The default is 800 tokens, and
the accepted range is 256 to 8192. Raise it for a reasoning model that spends
part of the budget before it answers:

```json
{"llm": {"mode": "inherit", "max_output_tokens": 2048}}
```

These Hermes-routed settings do not bypass Hermes trust grants or contain LLM credentials.

### Opt-in Native local extraction

To keep Native automatic extraction while using the Runtime's guarded model
transport, configure an already running OpenAI-compatible model service on a
literal loopback address. This is a Native profile option, not the standalone
MCP server or a change to the Hermes default:

```json
{
  "llm": {
    "mode": "runtime-local",
    "base_url": "http://127.0.0.1:11434/v1",
    "model": "your-local-structured-model"
  },
  "embedding": {"mode": "plugin"}
}
```

Keep the existing embedding provider, model, dimensions and fingerprint. The
local model service must support structured output; the Runtime validates the
result again before admitting memory. It disables redirects and environment
proxies, rejects encoded model responses before reading their bodies, and caps
uncompressed JSON at 4 MiB. It does not fall back to Hermes or use a host
provider credential. A loopback service can itself be backed by a remote
provider. This option only changes extraction; keeping all memory on-device
also requires local embeddings, embedded Qdrant and no remote shared
destinations.

If that service requires authentication, set `llm.api_key_env` to
`QDRANT_MEMORY_NATIVE_LLM_API_KEY` and provision that dedicated credential in the
matching Hermes profile's active secret scope. An absent or foreign-profile
secret refuses startup; the process environment and other provider keys are not
fallbacks. Do not write the key into the config file. An omitted setting means
no credential is transmitted.

Explicit memory tools, scope checks and the existing Ledger rules remain in
use. Try this on a disposable profile first. Pending events that still need a
model use the current profile's selected route during recovery. A model outage
retains failed events for operator retry; deterministic invalid responses are
quarantined for inspection instead of being written as memories. This mode
protects the selected request path; it does not remove the HTTPX dependency.

## Storage, limits and scope

| Setting | Default | Contract |
| --- | --- | --- |
| qdrant.collection | hermes_qdrant_memory | A separate plugin-managed collection with named dense vectors |
| qdrant.path | Active home/qdrant-memory/qdrant | Relative paths resolve against active home. Keep distinct across profiles |
| scope.user_id / agent_id | hermes-user / hermes | Explicit gateway authors take precedence for their turns. The agent may be null |
| search.top_k / candidate_k | 8 / 24 | Candidate count must be at least result count |
| write.max_attempts | 5 | Total attempt budget, not five retries after the first attempt |
| write.shutdown_timeout_seconds | 5 | Drain deadline. A timeout raises and retains writer ownership until in-flight I/O exits |
| limits.max_text_bytes | 65536 | UTF-8 text size. Optional explicit text truncation |
| limits.max_metadata_bytes | 32768 | Metadata oversize is always rejected |
| limits.max_payload_bytes | 131072 | Full payload oversize is always rejected |

The plugin accepts explicit JSON Qdrant credentials for compatibility, but setup
saves remove them. Prefer the profile's secret scope for all keys. Keep embedded paths
distinct across profiles. Writer leases live under each `HERMES_HOME`: separate
profiles do not coordinate ownership even on the same machine. Run only one writer
per destination across all profiles and hosts, including Server/Cloud. Stop all
of them before mutating maintenance commands. A shared absolute storage path does
not provide safe cross-profile ownership.
Changing scope does not automatically migrate or grant access to another scope's records.
