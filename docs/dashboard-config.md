# Hermes dashboard configuration

This development change adds a provider-owned dashboard panel for directory and
wheel installations. Hermes loads the root `config_schema.py` for a directory
installation and `qdrant_memory/config_schema.py` for a wheel installation.

The panel reads and writes the active profile's `qdrant-memory.json`. Omitted
fields retain their stored values. Clearing a non-secret field removes its stored
value so the default applies. Hermes stores submitted credentials in the profile's
`.env`; blank credential fields retain existing credentials. The panel returns
only whether a credential is set.

Invalid updates and unreadable existing configuration are refused without
replacing the file. If a legacy configuration contains an inline credential,
submit a replacement or configure the corresponding environment variable before
saving other dashboard fields.

Changing embeddings for an initialized profile requires selecting a different
collection or storage destination in the same save. The Runtime still checks the
destination collection's embedding fingerprint at startup. Changing the Qdrant
endpoint requires resubmitting the API key when that endpoint uses a credential.
Saving configuration does not migrate memories or change sharing permissions.

Running agents retain the configuration loaded at initialization. Restart Hermes
or the Gateway to apply saved changes.
