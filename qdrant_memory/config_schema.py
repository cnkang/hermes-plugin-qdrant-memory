"""Setup fields and dashboard storage helpers."""

import json
import os
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

if __package__ and __package__ in sys.modules:
    from .config import DEFAULTS, NATIVE_LLM_SECRET, merge, validate, validate_url
else:
    # Hermes discovers dashboard schemas by loading this file outside its package.
    import importlib.util

    _spec = importlib.util.spec_from_file_location(
        "_qdrant_memory_dashboard_defaults", Path(__file__).with_name("config.py")
    )
    _config = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_config)
    DEFAULTS = _config.DEFAULTS
    NATIVE_LLM_SECRET = _config.NATIVE_LLM_SECRET
    merge, validate, validate_url = _config.merge, _config.validate, _config.validate_url

_CONFIG_LOCK = RLock()


def read_stored_config(home):
    """Read existing settings strictly so a save cannot replace an unreadable file."""
    path = Path(home) / "qdrant-memory.json"
    try:
        data = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise ValueError("Cannot read existing plugin configuration") from None
    try:
        value = json.loads(data)
    except ValueError:
        raise ValueError("Existing plugin configuration is not valid JSON") from None
    if not isinstance(value, dict):
        raise ValueError("Plugin configuration must be an object")
    return value


def environment_qdrant_settings():
    """Resolve setup environment values through the active Hermes profile scope."""
    from .config import secret

    return {
        key: value
        for key, name in (("url", "QDRANT_URL"), ("api_key", "QDRANT_API_KEY"))
        if (value := secret(name))
    }


def get_config_schema():
    """Return Hermes setup fields with credential inputs marked as secrets."""
    environment = environment_qdrant_settings()
    fields = [
        {
            "key": "mode",
            "description": "Qdrant deployment",
            "default": "embedded",
            "choices": ["embedded", "server", "cloud"],
        },
        {
            "key": "url",
            "description": "Qdrant server/Cloud endpoint (blank for embedded)",
            "default": "",
        },
        {
            "key": "api_key",
            "description": "Qdrant Database API key (blank for local)",
            "secret": True,
            "env_var": "QDRANT_API_KEY",
            "required": False,
        },
        {
            "key": "embedding_provider",
            "description": "Embedding provider",
            "default": "ollama",
            "choices": ["ollama", "openai-compatible"],
        },
        {
            "key": "embedding_model",
            "description": "Embedding model",
            "default": DEFAULTS["embedding"]["model"],
        },
        {
            "key": "embedding_base_url",
            "description": "Embedding endpoint",
            "default": DEFAULTS["embedding"]["base_url"],
        },
        {
            "key": "embedding_dimensions",
            "description": "Embedding dimensions",
            "type": "integer",
            "default": DEFAULTS["embedding"]["dimensions"],
        },
        {
            "key": "embedding_api_key",
            "description": "Embedding API key (blank for Ollama)",
            "secret": True,
            "env_var": "EMBEDDING_API_KEY",
            "required": False,
        },
        {
            "key": "native_llm_api_key",
            "description": "Optional dedicated key for loopback runtime-local extraction",
            "secret": True,
            "env_var": NATIVE_LLM_SECRET,
            "required": False,
        },
    ]
    return [field for field in fields if field["key"] not in environment]


@contextmanager
def config_write_lock(hermes_home):
    """Serialize setup and dashboard read-modify-write operations across processes."""
    import portalocker

    home = Path(hermes_home).expanduser()
    with _CONFIG_LOCK:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = home / ".qdrant-memory-config.lock"
        if path.is_symlink():
            raise ValueError("Plugin configuration lock must not be a symbolic link")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "r+b") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Plugin configuration lock must be a regular file")
            deadline = time.monotonic() + 5
            while True:
                try:
                    portalocker.lock(stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
                    break
                except portalocker.exceptions.LockException:
                    if time.monotonic() >= deadline:
                        raise ValueError(
                            "Another process is saving plugin configuration; try again"
                        ) from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                portalocker.unlock(stream)


def save_config(values, hermes_home):
    """Serialize setup saves and preserve existing configuration when saving fails."""
    with config_write_lock(hermes_home):
        _save_config(values, hermes_home)


def _save_config(values, hermes_home):
    """Atomically save behavior settings with mode 0600 and strip embedded secrets."""
    from utils import atomic_json_write

    path = Path(hermes_home) / "qdrant-memory.json"
    existing = read_stored_config(hermes_home)
    cfg = merge(DEFAULTS, existing)
    environment = environment_qdrant_settings()
    _apply_qdrant_values(cfg, values, environment)
    _apply_embedding_values(cfg, values)
    _strip_embedded_secrets(cfg)
    validate(cfg)
    atomic_json_write(path, cfg, mode=0o600, fsync_dir=True)
    path.chmod(0o600)
    _report_environment_references(environment)


def _apply_qdrant_values(cfg, values, environment):
    """Apply submitted endpoint fields and keep environment references."""
    for key in ("mode", "url"):
        if key in values:
            cfg["qdrant"][key] = values[key] or None
    if "url" in environment:
        # Keep the environment reference, not a stale copy or a legacy explicit URL.
        cfg["qdrant"]["url"] = None
        cfg["qdrant"]["url_env"] = "QDRANT_URL"
        if cfg["qdrant"]["mode"] != "embedded":
            validate_url(
                environment["url"],
                cloud=cfg["qdrant"]["mode"] == "cloud",
                api_key=environment.get("api_key"),
            )
    if "api_key" in environment:
        cfg["qdrant"]["api_key_env"] = "QDRANT_API_KEY"


def _apply_embedding_values(cfg, values):
    """Apply the submitted embedding fields, coercing the dimension count."""
    for key in ("provider", "model", "base_url", "dimensions"):
        if "embedding_" + key in values:
            value = values["embedding_" + key]
            cfg["embedding"][key] = int(value) if key == "dimensions" else value


def _strip_embedded_secrets(cfg):
    """Remove secrets that belong to Hermes's .env wizard, including legacy keys."""
    cfg.get("qdrant", {}).pop("api_key", None)
    cfg.get("embedding", {}).pop("api_key", None)
    if "inherit_fallback" in cfg.get("embedding", {}):
        cfg["embedding"]["inherit_fallback"].pop("api_key", None)


def _report_environment_references(environment):
    """Tell the operator which credentials were reused without printing values."""
    for key in environment:
        name = "QDRANT_URL" if key == "url" else "QDRANT_API_KEY"
        print(f"  Using existing {name} from the active profile environment (value hidden).")


def _dashboard_schema():
    """Declare the provider-owned dashboard panel without reading profile data."""
    try:
        from plugins.memory.config_schema import (
            STORAGE_PROVIDER,
            ProviderConfigSchema,
            ProviderField,
            ProviderFieldOption,
        )
    except ImportError:
        return None

    def options(*values):
        """Build select options from supported configuration values."""
        return tuple(ProviderFieldOption(value=value, label=value) for value in values)

    fingerprint_info = (
        "Changing the embedding pipeline requires a new collection and an explicit migration. "
        "Existing collections retain their embedding fingerprint."
    )
    fastembed_info = (
        " FastEmbed requires model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        " and 384 dimensions; submit both values in the same save."
    )
    restart = " Restart Hermes or the Gateway to apply changes to running agents."
    return ProviderConfigSchema(
        name="qdrant-memory",
        label="Qdrant Memory",
        storage=STORAGE_PROVIDER,
        fields=(
            ProviderField(
                key="mode",
                label="Qdrant deployment",
                kind="select",
                default="embedded",
                options=options("embedded", "server", "cloud"),
                inline=True,
                group="Storage",
                description="Changing storage does not move existing memories." + restart,
            ),
            ProviderField(
                key="url",
                label="Qdrant server/Cloud endpoint",
                inline=True,
                group="Storage",
                description="Clear to use the endpoint from this profile's environment.",
            ),
            ProviderField(
                key="collection",
                label="Collection",
                default=DEFAULTS["qdrant"]["collection"],
                group="Storage",
                description="Selects a collection without copying or deleting existing memories.",
            ),
            ProviderField(
                key="api_key",
                label="Qdrant Database API key",
                kind="secret",
                env_key="QDRANT_API_KEY",
                group="Storage",
            ),
            ProviderField(
                key="embedding_provider",
                label="Embedding provider",
                kind="select",
                default=DEFAULTS["embedding"]["provider"],
                options=options("ollama", "openai-compatible", "fastembed"),
                group="Embeddings",
                info=fingerprint_info + fastembed_info,
            ),
            ProviderField(
                key="embedding_model",
                label="Embedding model",
                default=DEFAULTS["embedding"]["model"],
                group="Embeddings",
                info=fingerprint_info + fastembed_info,
            ),
            ProviderField(
                key="embedding_base_url",
                label="Embedding endpoint",
                default=DEFAULTS["embedding"]["base_url"],
                group="Embeddings",
                info=fingerprint_info,
            ),
            ProviderField(
                key="embedding_dimensions",
                label="Embedding dimensions",
                kind="number",
                default=str(DEFAULTS["embedding"]["dimensions"]),
                group="Embeddings",
                info=fingerprint_info + fastembed_info,
            ),
            ProviderField(
                key="embedding_api_key",
                label="Embedding API key",
                kind="secret",
                env_key="EMBEDDING_API_KEY",
                group="Embeddings",
            ),
            ProviderField(
                key="native_llm_api_key",
                label="Dedicated local extraction API key",
                kind="secret",
                env_key=NATIVE_LLM_SECRET,
                group="Extraction",
            ),
        ),
    )


CONFIG_SCHEMA = _dashboard_schema()
