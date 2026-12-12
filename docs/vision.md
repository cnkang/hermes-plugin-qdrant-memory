# Memory sovereignty

A user should be able to change agents, model providers or operators and still use the facts and decisions they chose to keep. The maintainer started this project after encountering usage and export constraints while using a hosted memory service. That experience explains the design goal. Service plans and policies change.

Qdrant Memory serves people who already use an agent and can manage a profile, credentials and storage. For example, a developer can keep a private preference in Hermes, then explicitly share a project constraint with a second agent. The Shared Owner validates that agent's credential and current grant. A repository name, file path or remembered instruction cannot authorize access. [Shared memory threat model](shared-memory/threat-model-v1.md)

## What the operator controls

- Choose embedded Qdrant, a self-hosted server or Qdrant Cloud. Decide where extraction and embedding run and who may receive the input. Remote endpoints introduce network dependencies, service terms and possible charges. Local operation consumes disk, memory, electricity and maintenance time. The project requires no project-operated subscription, gateway or telemetry. [Configuration](configuration.md)
- Keep readable memory text and essential metadata when changing systems. Embeddings depend on model and pipeline fingerprints. To switch an incompatible embedding model, export and re-embed into a fresh, explicitly authorized destination. Runtime 0.7.3's portable export is not a recovery point: it omits the Ledger, deletion fences, sharing grants, revision tokens and shared request receipts. Re-imported records are private. Verify the imported records and scopes before moving clients, authorize sharing separately and retain a coherent source backup. [Operations](operations.md) and [upgrade](upgrade.md)
- Keep authority with the operator. One writer owns a destination. Select permissions before sharing and recheck grants before recall or mutation. Preserve private memory, scoped deletion and replay fences across host changes. Backups have their own retention policy. A restored copy can include data deleted after its checkpoint. [Shared memory](shared-memory/README.md) and [recovery guidance](upgrade.md)

Managed services can fit a team that prefers a provider to operate infrastructure and support it. This project prioritizes user-controlled storage, a practical exit route and one shared Python Runtime across native Hermes and explicit MCP/CLI operations. Building a hosted service, a universal host adapter and a mandatory GUI falls outside that purpose. Compare deployment choices in the [dated comparison](comparison.md).

## First verified outcome

Choose the native Hermes route for automatic capture or the standalone MCP route for explicit memory actions. Give the agent a disposable, non-sensitive fact and start a fresh session with the same authorized scope. Ask a question that requires the fact without including the answer. Record whether the host actually wrote and recalled it. Before sharing, repeat with separate credentials and check that a reader outside the grant receives no shared record. [Installation and cross-session example](../INSTALL.md) and [shared setup](shared-memory/README.md)

See the [roadmap and proposed 1.0 gates](roadmap.md) for the difference between release capabilities and research goals.
