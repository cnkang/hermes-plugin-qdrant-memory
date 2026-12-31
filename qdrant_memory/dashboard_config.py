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
from .config_schema import _strip_embedded_secrets, config_write_lock, read_stored_config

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
_DEFAULT_SERVER_URL = "http://127.0.0.1:6333"


def _home(hermes_home):
    """Require the requested profile to match the active secret scope."""
    home = Path(hermes_home).expanduser().resolve()
    if home != active_home().expanduser().resolve():
        raise ValueError("Dashboard configuration must be accessed from its own profile")
    return home


class _FastEmbedError(Exception):
    """Identify an incomplete FastEmbed selection without exposing configuration."""


def _effective(stored):
    """Validate stored or candidate settings and hide internal validation details."""
    try:
        cfg = merge(DEFAULTS, stored)
        validate(cfg)
        return cfg
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        try:
            from .local_model import DIMENSIONS, MODEL_NAME

            emb = embedding_config(merge(DEFAULTS, stored))
            if emb.get("provider") == "fastembed" and (
                emb.get("model") != MODEL_NAME or emb.get("dimensions") != DIMENSIONS
            ):
                raise _FastEmbedError()
        except _FastEmbedError:
            raise ValueError(
                f"FastEmbed requires embedding model {MODEL_NAME} and {DIMENSIONS} dimensions; "
                "submit those values together with the FastEmbed provider"
            ) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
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


def _read_stored_fields(stored):
    """Populate initial dashboard field values and default placeholders."""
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
    return values, placeholders


def _apply_inherited_embeddings(cfg, values, placeholders):
    """Overlay effective inherited embedding settings and mark them read-only."""
    effective = embedding_config(cfg)
    for key, (group, name) in _FIELDS.items():
        if group != "embedding":
            continue
        # Hermes displays declared defaults for absent values, so return the
        # effective inherited value that the Runtime actually uses.
        values.pop(key, None)
        value = effective.get(name)
        invalid_url = key == "embedding_base_url" and not _safe_url(value)
        if invalid_url:
            placeholders[key] = "Stored endpoint is hidden because it is invalid"
        elif value is not None:
            values[key] = deepcopy(value)
        placeholders[key] = (
            placeholders[key] + " Inherited; edit in qdrant-memory.json."
            if invalid_url
            else "Inherited embedding setting; edit it in qdrant-memory.json."
        )


def _apply_url_placeholder(cfg, values, placeholders):
    """Show a credential-safe environment or default server endpoint placeholder."""
    url_env = cfg["qdrant"].get("url_env") or "QDRANT_URL"
    environment_url = secret(url_env)
    if environment_url and "url" not in values and "url" not in placeholders:
        placeholders["url"] = (
            environment_url if _safe_url(environment_url) else "Environment endpoint is invalid"
        )
    elif cfg["qdrant"]["mode"] == "server":
        placeholders.setdefault("url", _DEFAULT_SERVER_URL)


def _apply_secret_markers(cfg, values, placeholders):
    """Expose only boolean presence markers for configured credentials."""
    for key, (group, default) in _SECRETS.items():
        if _credential_name(cfg, key) != default:
            placeholders[key] = "This profile uses a custom credential variable"
            continue
        source = embedding_config(cfg) if group == "embedding" else cfg[group]
        # Only a boolean marker leaves this function; never return the credential itself.
        if source.get("api_key") or secret(default):
            values[key] = True


def read_config_fields(hermes_home):
    """Return only declared non-secret fields and credential-presence markers."""
    home = _home(hermes_home)
    stored = read_stored_config(home)
    cfg = _effective(stored)
    values, placeholders = _read_stored_fields(stored)
    if cfg["embedding"]["mode"] == "inherit":
        _apply_inherited_embeddings(cfg, values, placeholders)
    _apply_url_placeholder(cfg, values, placeholders)
    _apply_secret_markers(cfg, values, placeholders)
    return {"values": values, "placeholders": placeholders}


def _normalize_field_value(key, value):
    """Validate and normalize one submitted non-secret dashboard field value."""
    if key == "embedding_dimensions":
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
            or int(value) != value
        ):
            raise ValueError("embedding_dimensions must be a positive integer")
        return int(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid value for '{key}'")
    return value.strip()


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
        section[name] = _normalize_field_value(key, value)
    return result


def _normalize_endpoint(url):
    """Normalize endpoint syntax so aliases of the same server compare equal."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(str(url).strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _embedded_path(cfg, home=None):
    """Resolve the configured embedded Qdrant storage directory."""
    raw = cfg["qdrant"].get("path") or "qdrant-memory/qdrant"
    path = Path(raw).expanduser()
    if not path.is_absolute() and home is not None:
        path = Path(home) / path
    return path.resolve()


def _destination(cfg, home=None):
    """Describe the normalized destination without exposing credentials."""
    q = cfg["qdrant"]
    mode = q["mode"]
    collection = q["collection"]
    if mode == "embedded":
        return ("embedded", str(_embedded_path(cfg, home)), None, collection)
    url_env = q.get("url_env") or "QDRANT_URL"
    raw_url = q.get("url") or secret(url_env)
    if mode == "server" and not raw_url:
        raw_url = _DEFAULT_SERVER_URL
    if raw_url:
        return (mode, _normalize_endpoint(raw_url), None, collection)
    return (mode, None, url_env, collection)


def _embedded_collection_exists(cfg, home):
    """Return True when embedded storage metadata lists or may hold the collection."""
    import json

    meta_path = _embedded_path(cfg, home) / "meta.json"
    if not meta_path.exists():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        collections = meta.get("collections")
        if not isinstance(collections, dict):
            return True
        return cfg["qdrant"]["collection"] in collections
    except (OSError, ValueError, TypeError, AttributeError):
        return True


def _validate_qdrant_credentials(before, after, values, submitted):
    """Validate Qdrant endpoint changes and require re-submitting credentials on change."""
    q = deepcopy(after["qdrant"])
    if q.get("url"):
        try:
            validate_url(q["url"], cloud=q["mode"] == "cloud")
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid Qdrant endpoint") from None
    if q["mode"] == "embedded":
        return
    if "api_key" in submitted:
        q["api_key"] = values["api_key"]
    try:
        resolve_qdrant_secrets(q)
    except (ValueError, TypeError, KeyError):
        raise ValueError("Invalid Qdrant endpoint or missing scoped credential") from None

    previous = before["qdrant"]
    old_url = previous.get("url") or secret(previous.get("url_env") or "QDRANT_URL")
    if previous["mode"] == "server" and not old_url:
        old_url = _DEFAULT_SERVER_URL
    changed_endpoint = previous["mode"] == "embedded" or (old_url or "").rstrip("/") != (
        q.get("url") or ""
    ).rstrip("/")
    if changed_endpoint and q.get("api_key") and "api_key" not in submitted:
        raise ValueError("Changing the Qdrant endpoint requires submitting its API key again")


def _validate_embedding_credentials(before, after, values):
    """Validate embedding endpoint TLS and credential re-submission on endpoint changes."""
    emb = embedding_config(after)
    if emb["provider"] == "fastembed":
        return
    key = values.get("embedding_api_key") or emb.get("api_key")
    if not key:
        key = secret(emb.get("api_key_env") or "EMBEDDING_API_KEY")
    previous_emb = embedding_config(before)
    changed = previous_emb["provider"] == "fastembed" or (
        str(previous_emb.get("base_url") or "").rstrip("/")
        != str(emb.get("base_url") or "").rstrip("/")
    )
    if changed and key and not values.get("embedding_api_key"):
        if _credential_name(after, "embedding_api_key") != "EMBEDDING_API_KEY":
            raise ValueError(
                "Changing this embedding endpoint uses a custom credential variable; "
                "edit the profile configuration and its credential together"
            )
        raise ValueError("Changing the embedding endpoint requires submitting its API key again")
    try:
        validate_url(emb["base_url"], api_key=key, require_tls=True)
    except (ValueError, TypeError):
        raise ValueError("Invalid embedding endpoint") from None


def _validate_credentials(before, after, values):
    """Keep dashboard credentials in the variables Hermes writes and validate endpoints."""
    submitted = {key for key in _SECRETS if values.get(key)}
    for key in submitted:
        if _credential_name(after, key) != _SECRETS[key][1]:
            raise ValueError(f"'{key}' uses a custom credential variable; update that variable")
    _validate_qdrant_credentials(before, after, values, submitted)
    _validate_embedding_credentials(before, after, values)


def _legacy_sections(candidate):
    """Yield stored sections that may contain legacy inline credentials."""
    for group in ("qdrant", "embedding"):
        section = candidate.get(group, {})
        sections = [section]
        if group == "embedding" and isinstance(section, dict):
            fallback = section.get("inherit_fallback")
            if isinstance(fallback, dict):
                sections.append(fallback)
        for item in sections:
            if isinstance(item, dict) and item.get("api_key"):
                yield group, item


def _drop_echoed_inherited(before, values):
    """Ignore inherited embedding values resent unchanged by a full-form save."""
    effective = embedding_config(before)
    return {
        key: value
        for key, value in values.items()
        if not (
            key in _FIELDS
            and _FIELDS[key][0] == "embedding"
            and value is not None
            and type(value) is type(effective.get(_FIELDS[key][1]))
            and value == effective.get(_FIELDS[key][1])
        )
    }


def _check_embedding_destination_change(before, after, stored, home):
    """Prevent changing embeddings in place on an existing collection or destination."""
    if before["embedding"]["mode"] == "inherit":
        for key, (group, name) in _FIELDS.items():
            if group == "embedding" and before[group].get(name) != after[group].get(name):
                raise ValueError(
                    "Edit inherited embedding settings through the profile configuration"
                )
    if fingerprint(embedding_config(before)) == fingerprint(embedding_config(after)):
        return
    if _destination(before, home) != _destination(after, home):
        return
    has_local_state = (home / "qdrant-memory" / "state.db").exists()
    if before["qdrant"]["mode"] != "embedded":
        if has_local_state or stored.get("embedding"):
            raise ValueError(
                "Changing embeddings for a remote destination requires selecting a new "
                "collection or destination; migrate existing memories explicitly"
            )
    elif has_local_state or _embedded_collection_exists(before, home):
        raise ValueError(
            "Changing embeddings for existing memory requires a new collection; "
            "migrate existing memories explicitly"
        )


def _collect_legacy_replacements(candidate, values):
    """Validate legacy inline credentials and determine environment replacements."""
    replacements = {}
    for group, section in _legacy_sections(candidate):
        dashboard_key = "api_key" if group == "qdrant" else "embedding_api_key"
        env_name = section.get("api_key_env") or _SECRETS[dashboard_key][1]
        replacement = values.get(dashboard_key) if env_name == _SECRETS[dashboard_key][1] else None
        if replacement:
            replacements[env_name] = replacement
            continue
        environment = secret(env_name)
        if not environment:
            raise ValueError("Move the stored credential to the profile environment before saving")
        if environment != section["api_key"]:
            raise ValueError(
                "The stored credential differs from the profile environment credential; "
                "submit the credential to keep or resolve the conflict in the profile configuration"
            )
    return replacements


def _persist_legacy_replacements(before, after, replacements):
    """Write replacement credentials before stripping the only legacy inline copy."""
    old_q, new_q = before["qdrant"], after["qdrant"]
    old_emb, new_emb = embedding_config(before), embedding_config(after)
    qdrant_changed = "QDRANT_API_KEY" in replacements and (
        old_q["mode"] != new_q["mode"] or old_q.get("url") != new_q.get("url")
    )
    embedding_changed = "EMBEDDING_API_KEY" in replacements and (
        old_emb.get("provider") != new_emb.get("provider")
        or old_emb.get("base_url") != new_emb.get("base_url")
    )
    if qdrant_changed or embedding_changed:
        raise ValueError(
            "Replace the legacy stored credential in a separate save before changing its endpoint"
        )
    # Persist replacements before removing the only legacy copy. Hermes saves
    # the same submitted credentials again after this provider call returns.
    from hermes_cli.config import save_env_value

    for env_name, replacement in replacements.items():
        try:
            save_env_value(env_name, replacement)
            persisted = secret(env_name) == replacement
        except Exception:
            persisted = False
        if not persisted:
            raise ValueError(
                "Could not save the replacement credential; "
                "the plugin configuration was not changed"
            ) from None


def _preserve_empty_inherit_fallback(candidate, after):
    """Keep an explicit fallback when its only stored field was a credential."""
    fallback = candidate.get("embedding", {}).get("inherit_fallback")
    if (
        candidate.get("embedding", {}).get("mode") == "inherit"
        and isinstance(fallback, dict)
        and not fallback
    ):
        fallback["provider"] = embedding_config(after)["provider"]


def write_config_fields(values, hermes_home):
    """Validate and atomically persist a partial dashboard update without secrets."""
    if not isinstance(values, dict):
        raise ValueError("Dashboard configuration update must be an object")
    home = _home(hermes_home)
    with config_write_lock(home):
        _write_config_fields(values, home)


def _write_config_fields(values, home):
    """Apply one dashboard update while holding the profile's configuration lock."""
    from utils import atomic_json_write

    path = home / "qdrant-memory.json"
    stored = read_stored_config(home)
    before = _effective(stored)
    if before["embedding"]["mode"] == "inherit":
        # A full-form save may resend the inherited values displayed by the panel.
        values = _drop_echoed_inherited(before, values)
    try:
        candidate = _apply(stored, values)
    except (OverflowError, TypeError):
        raise ValueError("Invalid dashboard configuration value") from None
    after = _effective(candidate)
    _check_embedding_destination_change(before, after, stored, home)
    _validate_credentials(before, after, values)

    # Hermes v1.0.1 checks some credential locks only after the provider returns.
    submitted = [key for key in _SECRETS if values.get(key)]
    if submitted:
        from hermes_cli.config import require_env_writable

        for key in submitted:
            require_env_writable(_SECRETS[key][1], "set")

    replacements = _collect_legacy_replacements(candidate, values)
    if not any(key in _FIELDS for key in values) and not replacements:
        return

    _strip_embedded_secrets(candidate)
    _preserve_empty_inherit_fallback(candidate, after)
    _effective(candidate)
    if replacements:
        _persist_legacy_replacements(before, after, replacements)

    home.mkdir(parents=True, exist_ok=True)
    atomic_json_write(path, candidate, mode=0o600, fsync_dir=True)
    path.chmod(0o600)
