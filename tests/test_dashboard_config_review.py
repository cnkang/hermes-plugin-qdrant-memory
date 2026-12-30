"""Regression tests for dashboard credential, locking, and display behavior."""

import json
import subprocess
import sys
import time

import pytest

from qdrant_memory.config import load_config
from qdrant_memory.config_schema import save_config
from qdrant_memory.local_model import DIMENSIONS, MODEL_NAME

from . import test_dashboard_config as base
from .test_dashboard_config import write


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    """Reuse the dashboard profile fixture."""
    yield from base.dashboard.__wrapped__(tmp_path, monkeypatch)


class DirectDashboard:
    """Submit native dashboard values without requiring the optional web router."""

    def __init__(self, home, provider):
        """Bind the adapter to one disposable profile."""
        self.home = home
        self.provider = provider

    def _write_provider_own(self, schema, values):
        """Write native values and then save credentials as the host does."""
        from hermes_cli.config import save_env_value

        secrets = {field.key: field.env_key for field in schema.fields if field.is_secret}
        native = {}
        for key, value in values.items():
            if key in secrets:
                native[key] = value
            elif value == "":
                native[key] = None
            elif key == "embedding_dimensions":
                native[key] = int(value)
            else:
                native[key] = value
        self.provider.write_config_fields(native, self.home)
        for key, env_name in secrets.items():
            if values.get(key):
                save_env_value(env_name, values[key])

    def _declared_provider_payload(self, schema):
        """Expose provider-read values and placeholders for display assertions."""
        result = self.provider.read_config_fields(self.home)
        return {
            "fields": [
                {
                    "key": field.key,
                    "value": str(result["values"].get(field.key, field.default)),
                    "placeholder": result["placeholders"].get(field.key, ""),
                }
                for field in schema.fields
            ]
        }


@pytest.fixture
def routes(dashboard):
    """Provide a direct adapter that runs without FastAPI."""
    home, provider, _ = dashboard
    return DirectDashboard(home, provider)


@pytest.mark.parametrize("change", ["https://embedding-two.example/v1", ""])
def test_embedding_endpoint_change_requires_credential(routes, dashboard, monkeypatch, change):
    """Changing or clearing a credentialed embedding endpoint requires a new key."""
    home, _, schema = dashboard
    monkeypatch.setenv("EMBEDDING_API_KEY", "synthetic-embedding-key")
    path = write(
        home,
        {
            "embedding": {
                "provider": "openai-compatible",
                "base_url": "https://embedding-one.example/v1",
            }
        },
    )
    original = path.read_bytes()
    with pytest.raises(ValueError, match="embedding endpoint requires"):
        routes._write_provider_own(schema, {"embedding_base_url": change})
    assert path.read_bytes() == original

    routes._write_provider_own(
        schema,
        {"embedding_base_url": change, "embedding_api_key": "synthetic-new-embedding-key"},
    )
    expected = change or "http://127.0.0.1:11434"
    assert load_config(home)["embedding"]["base_url"] == expected
    assert "synthetic-new-embedding-key" not in path.read_text()


def test_embedding_endpoint_change_with_custom_or_local_credentials(dashboard, monkeypatch):
    """Custom credentials and transitions from local embeddings cannot silently reuse keys."""
    home, provider, _ = dashboard
    monkeypatch.setenv("CUSTOM_EMBEDDING_KEY", "synthetic-custom-key")
    path = write(
        home,
        {
            "embedding": {
                "base_url": "https://embedding-one.example",
                "api_key_env": "CUSTOM_EMBEDDING_KEY",
            }
        },
    )
    original = path.read_bytes()
    with pytest.raises(ValueError, match="custom credential"):
        provider.write_config_fields({"embedding_base_url": "https://embedding-two.example"}, home)
    assert path.read_bytes() == original

    monkeypatch.setenv("EMBEDDING_API_KEY", "synthetic-embedding-key")
    write(
        home,
        {
            "embedding": {
                "provider": "fastembed",
                "model": MODEL_NAME,
                "dimensions": DIMENSIONS,
            }
        },
    )
    with pytest.raises(ValueError, match="embedding endpoint requires"):
        provider.write_config_fields(
            {
                "embedding_provider": "ollama",
                "embedding_model": None,
                "embedding_dimensions": None,
            },
            home,
        )


@pytest.mark.parametrize(
    "field,env_name",
    [
        ("api_key", "QDRANT_API_KEY"),
        ("embedding_api_key", "EMBEDDING_API_KEY"),
        ("native_llm_api_key", "QDRANT_MEMORY_NATIVE_LLM_API_KEY"),
    ],
)
def test_locked_credential_refuses_entire_save(dashboard, monkeypatch, field, env_name):
    """A credential locked by Hermes prevents any configuration or credential write."""
    from hermes_cli import config as host_config

    home, provider, _ = dashboard
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-existing-key")
    path = write(home, {"qdrant": {"mode": "cloud", "url": "https://one.example"}})
    original = path.read_bytes()
    monkeypatch.setattr(
        host_config,
        "env_write_refusal",
        lambda key, action: "synthetic refusal" if key == env_name else None,
    )
    update = {field: "synthetic-new-key", "collection": "changed"}
    with pytest.raises(ValueError, match="synthetic refusal"):
        provider.write_config_fields(update, home)
    assert path.read_bytes() == original
    env = home / ".env"
    assert not env.exists() or "synthetic-new-key" not in env.read_text()


@pytest.mark.parametrize(
    "initial,field,group",
    [
        ({"qdrant": {"api_key": "synthetic-inline"}}, "api_key", "qdrant"),
        (
            {"embedding": {"api_key": "synthetic-inline"}},
            "embedding_api_key",
            "embedding",
        ),
        (
            {
                "embedding": {
                    "mode": "inherit",
                    "inherit_fallback": {"api_key": "synthetic-inline"},
                }
            },
            "embedding_api_key",
            "fallback",
        ),
    ],
)
def test_secret_only_save_replaces_legacy_inline_credential(
    routes, dashboard, initial, field, group
):
    """A credential-only save removes and replaces the legacy inline credential."""
    home, _, schema = dashboard
    path = write(home, initial)
    routes._write_provider_own(schema, {field: "synthetic-replacement"})
    assert "synthetic-inline" not in path.read_text()
    assert "synthetic-replacement" not in path.read_text()
    cfg = load_config(home)
    if group == "fallback":
        from qdrant_memory.config import embedding_config, secret

        effective = embedding_config(cfg)
        assert secret(effective["api_key_env"]) == "synthetic-replacement"
    else:
        env_name = "QDRANT_API_KEY" if group == "qdrant" else "EMBEDDING_API_KEY"
        from qdrant_memory.config import secret

        assert secret(env_name) == "synthetic-replacement"


def test_failed_legacy_replacement_preserves_inline_credential(dashboard, monkeypatch):
    """Failure to persist a replacement leaves the legacy credential in place."""
    from hermes_cli import config as host_config

    home, provider, _ = dashboard
    path = write(home, {"qdrant": {"api_key": "synthetic-inline"}})
    original = path.read_bytes()

    def fail(*args, **kwargs):
        """Simulate a failed credential write."""
        raise OSError("synthetic failure")

    monkeypatch.setattr(host_config, "save_env_value", fail)
    with pytest.raises(ValueError, match="Could not save the replacement"):
        provider.write_config_fields({"api_key": "synthetic-replacement"}, home)
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "initial,env_name",
    [
        ({"qdrant": {"api_key": "synthetic-inline"}}, "QDRANT_API_KEY"),
        ({"embedding": {"api_key": "synthetic-inline"}}, "EMBEDDING_API_KEY"),
        (
            {
                "embedding": {
                    "mode": "inherit",
                    "inherit_fallback": {"api_key": "synthetic-inline"},
                }
            },
            "EMBEDDING_API_KEY",
        ),
    ],
)
def test_unrelated_save_preserves_conflicting_legacy_credential(
    dashboard, monkeypatch, initial, env_name
):
    """An unrelated save cannot silently switch between different credentials."""
    home, provider, _ = dashboard
    monkeypatch.setenv(env_name, "synthetic-environment")
    path = write(home, initial)
    original = path.read_bytes()
    with pytest.raises(ValueError, match="differs from the profile environment"):
        provider.write_config_fields({"collection": "another"}, home)
    assert path.read_bytes() == original


@pytest.mark.parametrize("first", ["dashboard", "setup"])
def test_configuration_writes_exclude_other_processes(dashboard, monkeypatch, first):
    """Both configuration writers hold a process-wide profile lock during the save."""
    import utils

    home, provider, _ = dashboard
    path = write(home, {})
    original = utils.atomic_json_write
    processes = []

    def interleaved(*args, **kwargs):
        """Start another process while the first writer is about to commit."""
        if not processes:
            code = (
                "import sys; from pathlib import Path; "
                "from qdrant_memory.config_schema import save_config; "
                "Path(sys.argv[2]).write_text('ready'); "
                "save_config({'embedding_model':'second-process'}, sys.argv[1])"
            )
            ready = home / "ready"
            process = subprocess.Popen(
                [sys.executable, "-c", code, str(home), str(ready)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            processes.append(process)
            deadline = time.monotonic() + 20
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert ready.exists()
            time.sleep(0.3)
            assert process.poll() is None
        return original(*args, **kwargs)

    monkeypatch.setattr(utils, "atomic_json_write", interleaved)
    try:
        if first == "dashboard":
            provider.write_config_fields({"collection": "first-process"}, home)
        else:
            save_config({"embedding_dimensions": 3}, home)
        _, error = processes[0].communicate(timeout=20)
        assert processes[0].returncode == 0, error
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
    saved = json.loads(path.read_text())
    assert saved["embedding"]["model"] == "second-process"
    if first == "dashboard":
        assert saved["qdrant"]["collection"] == "first-process"
    else:
        assert saved["embedding"]["dimensions"] == 3


def test_dashboard_displays_effective_inherited_embeddings(routes, dashboard):
    """Inherited embeddings show their effective values and survive a full-form save."""
    home, provider, schema = dashboard
    initial = {
        "embedding": {
            "mode": "inherit",
            "inherit_fallback": {
                "provider": "openai-compatible",
                "model": "inherited-model",
                "base_url": "https://inherited.example",
                "dimensions": 3,
            },
        }
    }
    path = write(home, initial)
    fields = {f["key"]: f for f in routes._declared_provider_payload(schema)["fields"]}
    assert fields["embedding_provider"]["value"] == "openai-compatible"
    assert fields["embedding_model"]["value"] == "inherited-model"
    assert fields["embedding_base_url"]["value"] == "https://inherited.example"
    assert fields["embedding_dimensions"]["value"] == "3"
    assert "Inherited" in fields["embedding_model"]["placeholder"]

    routes._write_provider_own(
        schema,
        {
            "embedding_provider": "openai-compatible",
            "embedding_model": "inherited-model",
            "embedding_base_url": "https://inherited.example",
            "embedding_dimensions": "3",
            "collection": "another",
        },
    )
    assert json.loads(path.read_text())["embedding"] == initial["embedding"]
    with pytest.raises(ValueError, match="inherited embedding"):
        provider.write_config_fields({"embedding_model": "different"}, home)


def test_fastembed_selection_explains_required_settings(dashboard):
    """An incomplete FastEmbed selection reports the required model and dimensions."""
    home, provider, schema = dashboard
    path = write(home, {})
    original = path.read_bytes()
    fields = {f.key: f for f in schema.fields}
    for key in ("embedding_provider", "embedding_model", "embedding_dimensions"):
        assert MODEL_NAME in fields[key].info
        assert str(DIMENSIONS) in fields[key].info
    with pytest.raises(ValueError, match="FastEmbed requires"):
        provider.write_config_fields({"embedding_provider": "fastembed"}, home)
    assert path.read_bytes() == original
    provider.write_config_fields(
        {
            "embedding_provider": "fastembed",
            "embedding_model": MODEL_NAME,
            "embedding_dimensions": DIMENSIONS,
        },
        home,
    )
    assert json.loads(path.read_text())["embedding"]["provider"] == "fastembed"


@pytest.mark.parametrize(
    ("initial", "update", "env"),
    [
        (
            {
                "qdrant": {"mode": "server", "url": "http://127.0.0.1:6333"},
                "embedding": {"dimensions": 3},
            },
            {"url": "", "embedding_model": "other-model"},
            {},
        ),
        (
            {
                "qdrant": {"mode": "server", "url": "http://127.0.0.1:6333"},
                "embedding": {"dimensions": 3},
            },
            {"url": "http://127.0.0.1:6333/", "embedding_model": "other-model"},
            {},
        ),
        (
            {
                "qdrant": {"mode": "server", "url": "http://127.0.0.1:6333"},
                "embedding": {"dimensions": 3},
            },
            {"url": "", "embedding_model": "other-model"},
            {"QDRANT_URL": "http://127.0.0.1:6333/"},
        ),
    ],
)
def test_embedding_change_blocked_across_endpoint_aliases(
    dashboard, monkeypatch, initial, update, env
):
    """Clearing, trailing-slash, or env-aliased server URLs cannot bypass the embedding guard."""
    home, provider, _ = dashboard
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    path = write(home, initial)
    ledger = home / "qdrant-memory" / "state.db"
    ledger.parent.mkdir(exist_ok=True)
    ledger.write_bytes(b"synthetic ledger")
    original = path.read_bytes()
    with pytest.raises(ValueError, match="new collection"):
        provider.write_config_fields(update, home)
    assert path.read_bytes() == original


def test_embedding_change_blocked_by_embedded_meta_without_ledger(dashboard):
    """Embedded metadata (or corrupt metadata) blocks in-place embedding switches even without state.db."""
    home, provider, _ = dashboard
    qpath = home / "qdrant-memory" / "qdrant"
    qpath.mkdir(parents=True)
    meta = qpath / "meta.json"
    meta.write_text(
        json.dumps(
            {
                "collections": {
                    "hermes_qdrant_memory": {
                        "vectors": {"dense": {"size": 3, "distance": "Cosine"}}
                    }
                }
            }
        )
    )
    path = write(home, {"qdrant": {"mode": "embedded"}, "embedding": {"dimensions": 3}})
    original = path.read_bytes()
    with pytest.raises(ValueError, match="new collection"):
        provider.write_config_fields({"embedding_model": "other-model"}, home)
    assert path.read_bytes() == original

    meta.write_text("{corrupt")
    with pytest.raises(ValueError, match="new collection"):
        provider.write_config_fields({"embedding_model": "other-model"}, home)
    assert path.read_bytes() == original

    provider.write_config_fields(
        {"embedding_model": "other-model", "collection": "fresh_collection"}, home
    )
    saved = json.loads(path.read_text())
    assert saved["embedding"]["model"] == "other-model"
    assert saved["qdrant"]["collection"] == "fresh_collection"


def test_embedding_change_blocked_for_unverified_remote_collection(dashboard):
    """Remote destinations without a local ledger refuse in-place embedding switches."""
    home, provider, _ = dashboard
    path = write(
        home,
        {
            "qdrant": {"mode": "server", "url": "http://127.0.0.1:6333"},
            "embedding": {"dimensions": 3},
        },
    )
    original = path.read_bytes()
    with pytest.raises(ValueError, match="remote destination"):
        provider.write_config_fields({"embedding_model": "other-model"}, home)
    assert path.read_bytes() == original

    provider.write_config_fields(
        {"embedding_model": "other-model", "collection": "fresh_remote_collection"}, home
    )
    saved = json.loads(path.read_text())
    assert saved["embedding"]["model"] == "other-model"
    assert saved["qdrant"]["collection"] == "fresh_remote_collection"
