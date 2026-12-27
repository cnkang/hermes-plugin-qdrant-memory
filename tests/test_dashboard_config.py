"""Dashboard discovery and partial configuration through the real Hermes host."""

import importlib.util
import json
from pathlib import Path

import pytest
from hermes_cli.web_routers import memory_providers as routes
from plugins.memory import config_schema as host_schema

from qdrant_memory.config_schema import save_config
from qdrant_memory.provider import QdrantMemoryProvider

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    """Install the directory plugin into a disposable Hermes profile."""
    home = tmp_path / "home"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "qdrant-memory").symlink_to(ROOT, target_is_directory=True)
    (home / "config.yaml").write_text("plugins:\n  isolation: in_process\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    for name in (
        "QDRANT_URL",
        "QDRANT_API_KEY",
        "EMBEDDING_API_KEY",
        "QDRANT_MEMORY_NATIVE_LLM_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    host_schema._SCHEMA_CACHE.clear()
    provider = QdrantMemoryProvider()
    monkeypatch.setattr(routes, "_provider_instance", lambda schema: provider)
    schema = host_schema.get_provider_config_schema("qdrant-memory")
    assert schema is not None
    yield home, provider, schema
    host_schema._SCHEMA_CACHE.clear()


def write(home, value):
    """Write synthetic profile configuration and return its path."""
    path = home / "qdrant-memory.json"
    path.write_text(json.dumps(value))
    return path


@pytest.mark.parametrize("relative", ["config_schema.py", "qdrant_memory/config_schema.py"])
def test_both_schema_files_load_outside_a_package(relative):
    """Directory and wheel installations both expose the same dashboard declaration."""
    spec = importlib.util.spec_from_file_location(
        "_hermes_memory_config_schema.probe", ROOT / relative
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.CONFIG_SCHEMA.name == "qdrant-memory"
    assert module.CONFIG_SCHEMA.storage == "provider"
    assert callable(module.get_config_schema)


def test_dashboard_partial_updates_clearing_and_secrets(dashboard):
    """The host preserves omitted fields, clears submitted fields and stores secrets separately."""
    home, provider, schema = dashboard
    path = write(
        home,
        {
            "scope": {"user_id": "alice", "agent_id": "agent"},
            "qdrant": {"mode": "server", "url": "http://127.0.0.1:6333"},
            "search": {"top_k": 3},
            "future_setting": {"keep": True},
        },
    )
    routes._write_provider_own(
        schema,
        {"embedding_dimensions": "3", "api_key": "synthetic-dashboard-secret"},
    )
    saved = json.loads(path.read_text())
    assert saved["embedding"]["dimensions"] == 3
    assert saved["scope"] == {"user_id": "alice", "agent_id": "agent"}
    assert saved["search"] == {"top_k": 3}
    assert saved["future_setting"] == {"keep": True}
    assert "synthetic-dashboard-secret" not in path.read_text()
    assert "synthetic-dashboard-secret" in (home / ".env").read_text()

    payload = routes._declared_provider_payload(schema)
    fields = {field["key"]: field for field in payload["fields"]}
    assert fields["embedding_dimensions"]["value"] == "3"
    assert fields["api_key"]["value"] == ""
    assert fields["api_key"]["is_set"] is True
    assert "synthetic-dashboard-secret" not in json.dumps(payload)
    assert "synthetic-dashboard-secret" not in json.dumps(provider.read_config_fields(home))

    routes._write_provider_own(schema, {"url": "", "api_key": ""})
    saved = json.loads(path.read_text())
    assert "url" not in saved["qdrant"]
    assert saved["qdrant"]["mode"] == "server"
    assert "synthetic-dashboard-secret" in (home / ".env").read_text()
    assert provider.lifecycle_state == "NEW"


@pytest.mark.parametrize(
    "update",
    [
        {"embedding_dimensions": "2.5"},
        {"embedding_dimensions": "0"},
        {"url": "https://user:password@example.com"},
        {"embedding_base_url": "http://remote.example"},
        {"mode": "cloud"},
    ],
)
def test_invalid_dashboard_update_preserves_config_and_secrets(dashboard, update):
    """Rejected updates leave both the previous configuration and credentials unchanged."""
    home, _, schema = dashboard
    path = write(home, {"qdrant": {"mode": "embedded"}, "embedding": {"dimensions": 3}})
    original = path.read_bytes()
    with pytest.raises(ValueError):
        routes._write_provider_own(
            schema, {**update, "embedding_api_key": "synthetic-rejected-secret"}
        )
    assert path.read_bytes() == original
    env = home / ".env"
    assert not env.exists() or "synthetic-rejected-secret" not in env.read_text()


@pytest.mark.parametrize("content", ["{broken", "[]"])
def test_unreadable_configuration_is_never_overwritten(dashboard, content):
    """Dashboard and setup saves refuse to replace malformed existing configuration."""
    home, provider, _ = dashboard
    path = home / "qdrant-memory.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        provider.write_config_fields({"mode": "embedded"}, home)
    with pytest.raises(ValueError):
        save_config({"mode": "embedded"}, home)
    assert path.read_text() == content


def test_embedding_change_requires_new_collection_for_existing_memory(dashboard):
    """Changing an initialized profile's embeddings requires selecting another collection."""
    home, provider, _ = dashboard
    path = write(home, {"embedding": {"dimensions": 3}})
    ledger = home / "qdrant-memory" / "state.db"
    ledger.parent.mkdir()
    ledger.write_bytes(b"synthetic ledger")
    original = path.read_bytes()

    provider.write_config_fields({"embedding_dimensions": 3}, home)
    with pytest.raises(ValueError, match="new collection"):
        provider.write_config_fields({"embedding_model": "different-model"}, home)
    assert json.loads(path.read_text()) == json.loads(original)

    provider.write_config_fields(
        {"embedding_model": "different-model", "collection": "new_collection"}, home
    )
    saved = json.loads(path.read_text())
    assert saved["embedding"]["model"] == "different-model"
    assert saved["qdrant"]["collection"] == "new_collection"
    assert ledger.read_bytes() == b"synthetic ledger"


def test_endpoint_change_requires_explicit_credential(dashboard, monkeypatch):
    """A new remote endpoint cannot silently receive the previous endpoint's credential."""
    home, provider, _ = dashboard
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-existing-secret")
    path = write(home, {"qdrant": {"mode": "cloud", "url": "https://one.example"}})
    original = path.read_bytes()
    with pytest.raises(ValueError, match="API key again"):
        provider.write_config_fields({"url": "https://two.example"}, home)
    assert path.read_bytes() == original
    provider.write_config_fields(
        {"url": "https://two.example", "api_key": "synthetic-new-secret"}, home
    )
    assert json.loads(path.read_text())["qdrant"]["url"] == "https://two.example"
    assert "synthetic-new-secret" not in path.read_text()


def test_dashboard_refuses_other_profile_and_custom_secret_mismatch(dashboard, tmp_path):
    """Dashboard operations respect profile boundaries and custom credential variables."""
    home, provider, _ = dashboard
    other = tmp_path / "other"
    other.mkdir()
    write(other, {"qdrant": {"collection": "other"}})
    with pytest.raises(ValueError, match="own profile"):
        provider.read_config_fields(other)
    with pytest.raises(ValueError, match="own profile"):
        provider.write_config_fields({"collection": "changed"}, other)

    path = write(home, {"qdrant": {"api_key_env": "CUSTOM_QDRANT_KEY"}})
    original = path.read_bytes()
    with pytest.raises(ValueError, match="custom credential"):
        provider.write_config_fields({"api_key": "synthetic-secret"}, home)
    with pytest.raises(ValueError, match="Unknown"):
        provider.write_config_fields({"scope": "changed"}, home)
    assert path.read_bytes() == original


def test_legacy_inline_credential_is_not_returned_or_lost(dashboard, monkeypatch):
    """Legacy credentials remain hidden and are removed only when a replacement exists."""
    home, provider, _ = dashboard
    path = write(home, {"qdrant": {"api_key": "synthetic-legacy-secret"}})
    assert "synthetic-legacy-secret" not in json.dumps(provider.read_config_fields(home))
    with pytest.raises(ValueError, match="Move the stored credential"):
        provider.write_config_fields({"collection": "another"}, home)
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-environment-secret")
    provider.write_config_fields({"collection": "another"}, home)
    assert "api_key" not in json.loads(path.read_text())["qdrant"]
