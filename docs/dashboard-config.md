# Hermes dashboard configuration

This development change adds a provider-owned dashboard panel for directory,
wheel and Catalog installations. Hermes loads the root `config_schema.py` for a
directory or Catalog checkout and `qdrant_memory/config_schema.py` for a wheel
installation.

The panel reads and writes the active profile's `qdrant-memory.json`. Omitted
fields retain their stored values. Clearing a non-secret field removes its stored
value so the default applies. Hermes stores submitted credentials in the profile's
`.env`; blank credential fields retain existing credentials. The panel returns
only whether a credential is set.

Invalid updates and unreadable existing configuration are refused without
replacing the file. Before writing, the panel checks that Hermes allows every
submitted credential to be saved. Submitting a replacement for a legacy inline
credential saves the replacement to `.env` and removes the inline value. Replace
a legacy credential separately before changing its endpoint. If an inline
credential differs from the environment credential, an unrelated save is refused
until the operator explicitly chooses a credential.

Changing embeddings for an initialized profile requires selecting a different
collection or storage destination in the same save. The Runtime still checks the
destination collection's embedding fingerprint at startup. Changing the Qdrant
endpoint or the embedding endpoint requires resubmitting that endpoint's API key
when it uses a credential. For a custom credential variable, edit the profile
configuration and credential together. Saving configuration does not migrate
memories or change sharing permissions.

Inherited embedding settings are displayed using the effective fallback values.
Edit inherited settings in `qdrant-memory.json`. FastEmbed requires
`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` and 384 dimensions.

Setup and dashboard saves use a per-profile lock file,
`.qdrant-memory-config.lock`, to serialize updates across processes.

## Separate credential writes

Hermes normally writes submitted credentials to `.env` after the plugin has saved
`qdrant-memory.json`. These are separate files, and Hermes does not provide a
transaction covering both. If the credential write fails, the process stops, or
another process starts between the writes, the new endpoint can remain paired
with the previous credential. Two saves interleaved between these writes can
also mix endpoints and credentials.

The plugin checks credential write permissions before saving and persists
replacements for legacy inline credentials before removing those legacy values.
It does not store credential hashes or additional copies of secrets. Completely
closing this gap requires a transactional Hermes API or persistent Runtime state
that blocks use until a credential transition is confirmed.

After a failed save that involved an endpoint and a credential, stop Hermes and
check both the endpoint in `qdrant-memory.json` and the corresponding credential
in the profile's `.env` before restarting. Restore the previous endpoint or set
the intended credential as needed.

Running agents retain the configuration loaded at initialization. Restart Hermes
or the Gateway to apply saved changes.
