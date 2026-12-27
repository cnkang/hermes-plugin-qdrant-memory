"""Partial, secret-safe reads and writes for the Hermes dashboard configuration."""

import math
from copy import deepcopy
from pathlib import Path

from .config import (
    DEFAULTS,
    NATIVE_LLM_SECRET,
    active_home,
    embedding_config,
    fingerprint,
    merge,
    resolve_qdrant_secrets,
    secret,
    validate,
    validate_url,
)
from .config_schema import _CONFIG_LOCK, _strip_embedded_secrets, read_stored_config

_FIELDS = {
    "mode": ("qdrant", "mode"),
    "url": ("qdrant", "url"),
    "collection": ("qdrant", "collection"),
    "embedding_provider": ("embedding", "provider"),
    "embedding_model": ("embedding", "model"),
    "embedding_base_url": ("embedding", "base_url"),
    "embedding_dimensions": ("embedding", "dimensions"),
}
_SECRETS = {
    "api_key": ("qdrant", "QDRANT_API_KEY"),
    "embedding_api_key": ("embedding", "EMBEDDING_API_KEY"),
    "native_llm_api_key": ("llm", NATIVE_LLM_SECRET),
}


def _home(hermes_home):
    """Require the requested profile to match the active secret scope."""
    home = Path(hermes_home).expanduser().resolve()
    if home != active_home().expanduser().resolve():
        raise ValueError("Dashboard configuration must be accessed from its own profile")
    return home


def _effective(stored):
    """Validate stored or candidate settings and hide internal validation details."""
    try:
        cfg = merge(DEFAULTS, stored)
        validate(cfg)
        return cfg
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise ValueError("Invalid Qdrant Memory configuration") from None


def _safe_url(value):
    """Report whether an endpoint can be displayed without exposing credentials."""
    try:
        validate_url(value)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _credential_name(cfg, key):
    """Return the environment variable that supplies one dashboard credential."""
    group, default = _SECRETS[key]
    if group == "qdrant":
        return cfg["qdrant"].get("api_key_env") or default
    if group == "embedding":
        return embedding_config(cfg).get("api_key_env") or default
    return cfg["llm"].get("api_key_env") or default


def read_config_fields(hermes_home):
    """Return only declared non-secret fields and credential-presence markers."""
    home = _home(hermes_home)
    stored = read_stored_config(home)
    cfg = _effective(stored)
    values, placeholders = {}, {}
    for key, (group, name) in _FIELDS.items():
        section = stored.get(group, {})
        value = section.get(name)
        if value is not None:
            if key in {"url", "embedding_base_url"} and not _safe_url(value):
                placeholders[key] = "Stored endpoint is hidden because it is invalid"
            else:
                values[key] = deepcopy(value)
        default = DEFAULTS[group][name]
        if default is not None:
            placeholders.setdefault(key, str(default))

    url_env = cfg["qdrant"].get("url_env") or "QDRANT_URL"
    environment_url = secret(url_env)
    if environment_url and "url" not in values and "url" not in placeholders:
        placeholders["url"] = (
            environment_url if _safe_url(environment_url) else "Environment endpoint is invalid"
        )
    elif cfg["qdrant"]["mode"] == "server":
        placeholders.setdefault("url", "http://127.0.0.1:6333")

    for key, (group, default) in _SECRETS.items():
        if _credential_name(cfg, key) != default:
            placeholders[key] = "This profile uses a custom credential variable"
            continue
        source = embedding_config(cfg) if group == "embedding" else cfg[group]
        # Only a boolean marker leaves this function; never return the credential itself.
        if source.get("api_key") or secret(default):
            values[key] = True
    return {"values": values, "placeholders": placeholders}


def _apply(stored, values):
    """Apply submitted non-secret fields to a copy of the stored configuration."""
    result = deepcopy(stored)
    for key, value in values.items():
        if key in _SECRETS:
            if value is not None and not isinstance(value, str):
                raise ValueError(f"Invalid value for '{key}'")
            continue
        if key not in _FIELDS:
            raise ValueError("Unknown dashboard configuration field")
        group, name = _FIELDS[key]
        section = result.setdefault(group, {})
        if not isinstance(section, dict):
            raise ValueError("Invalid Qdrant Memory configuration")
        if value is None or value == "":
            section.pop(name, None)
            continue
        if key == "embedding_dimensions":
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
                or int(value) != value
            ):
                raise ValueError("embedding_dimensions must be a positive integer")
            value = int(value)
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid value for '{key}'")
        else:
            value = value.strip()
        section[name] = value
    return result


def _destination(cfg):
    """Describe the configured destination without resolving credentials."""
    q = cfg["qdrant"]
    return (
        q["mode"],
        q.get("url"),
        q.get("url_env"),
        q.get("path"),
        q["collection"],
    )


def _validate_credentials(before, after, values):
    """Keep dashboard credentials in the variables Hermes writes and validate endpoints."""
    submitted = {key for key in _SECRETS if values.get(key)}
    for key in submitted:
        if _credential_name(after, key) != _SECRETS[key][1]:
            raise ValueError(f"'{key}' uses a custom credential variable; update that variable")

    q = deepcopy(after["qdrant"])
    if q.get("url"):
        try:
            validate_url(q["url"], cloud=q["mode"] == "cloud")
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid Qdrant endpoint") from None
    if q["mode"] != "embedded":
        if "api_key" in submitted:
            q["api_key"] = values["api_key"]
        try:
            resolve_qdrant_secrets(q)
        except (ValueError, TypeError, KeyError):
            raise ValueError("Invalid Qdrant endpoint or missing scoped credential") from None

        previous = before["qdrant"]
        old_url = previous.get("url") or secret(previous.get("url_env") or "QDRANT_URL")
        if previous["mode"] == "server" and not old_url:
            old_url = "http://127.0.0.1:6333"
        changed_endpoint = previous["mode"] == "embedded" or (old_url or "").rstrip("/") != (
            q.get("url") or ""
        ).rstrip("/")
        if changed_endpoint and q.get("api_key") and "api_key" not in submitted:
            raise ValueError("Changing the Qdrant endpoint requires submitting its API key again")

    emb = embedding_config(after)
    if emb["provider"] != "fastembed":
        key = values.get("embedding_api_key") or emb.get("api_key")
        if not key:
            key = secret(emb.get("api_key_env") or "EMBEDDING_API_KEY")
        try:
            validate_url(emb["base_url"], api_key=key, require_tls=True)
        except (ValueError, TypeError):
            raise ValueError("Invalid embedding endpoint") from None


def write_config_fields(values, hermes_home):
    """Validate and atomically persist a partial dashboard update without secrets."""
    from utils import atomic_json_write

    if not isinstance(values, dict):
        raise ValueError("Dashboard configuration update must be an object")
    home = _home(hermes_home)
    path = home / "qdrant-memory.json"
    with _CONFIG_LOCK:
        stored = read_stored_config(home)
        before = _effective(stored)
        try:
            candidate = _apply(stored, values)
        except (OverflowError, TypeError):
            raise ValueError("Invalid dashboard configuration value") from None
        after = _effective(candidate)

        old_embedding = fingerprint(embedding_config(before))
        new_embedding = fingerprint(embedding_config(after))
        if before["embedding"]["mode"] == "inherit":
            for key, (group, name) in _FIELDS.items():
                if group == "embedding" and before[group].get(name) != after[group].get(name):
                    raise ValueError(
                        "Edit inherited embedding settings through the profile configuration"
                    )
        if (
            old_embedding != new_embedding
            and _destination(before) == _destination(after)
            and (home / "qdrant-memory" / "state.db").exists()
        ):
            raise ValueError(
                "Changing embeddings for existing memory requires a new collection; "
                "migrate existing memories explicitly"
            )

        _validate_credentials(before, after, values)
        if not any(key in _FIELDS for key in values):
            return

        # Preserve legacy inline credentials only by refusing a write that would lose
        # the sole credential. The operator must first move it to the profile's .env.
        for group in ("qdrant", "embedding"):
            sections = [candidate.get(group, {})]
            if group == "embedding" and isinstance(candidate.get(group), dict):
                fallback = candidate[group].get("inherit_fallback")
                if isinstance(fallback, dict):
                    sections.append(fallback)
            for section in sections:
                if isinstance(section, dict) and section.get("api_key"):
                    dashboard_key = "api_key" if group == "qdrant" else "embedding_api_key"
                    env_name = section.get("api_key_env") or _SECRETS[dashboard_key][1]
                    replacement = (
                        values.get(dashboard_key)
                        if env_name == _SECRETS[dashboard_key][1]
                        else None
                    )
                    if not replacement and not secret(env_name):
                        raise ValueError(
                            "Move the stored credential to the profile environment before saving"
                        )
        _strip_embedded_secrets(candidate)
        home.mkdir(parents=True, exist_ok=True)
        atomic_json_write(path, candidate, mode=0o600, fsync_dir=True)
        path.chmod(0o600)
