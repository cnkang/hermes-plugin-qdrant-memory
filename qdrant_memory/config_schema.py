"""Setup fields and dashboard storage helpers."""

from pathlib import Path

from .config import DEFAULTS, NATIVE_LLM_SECRET, merge, validate, validate_url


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


def save_config(values, hermes_home):
    """Atomically save behavior settings with mode 0600 and strip embedded secrets."""
    from utils import atomic_json_write, read_json_or_empty

    path = Path(hermes_home) / "qdrant-memory.json"
    existing = read_json_or_empty(path) if path.exists() else {}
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
    cfg["qdrant"].pop("api_key", None)
    cfg["embedding"].pop("api_key", None)
    if "inherit_fallback" in cfg["embedding"]:
        cfg["embedding"]["inherit_fallback"].pop("api_key", None)


def _report_environment_references(environment):
    """Tell the operator which credentials were reused without printing values."""
    for key in environment:
        name = "QDRANT_URL" if key == "url" else "QDRANT_API_KEY"
        print(f"  Using existing {name} from the active profile environment (value hidden).")
