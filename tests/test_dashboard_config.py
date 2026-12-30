"""Dashboard discovery and partial configuration through the real Hermes host."""

import importlib.util
import json
from pathlib import Path

import pytest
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
        # Hermes can publish credentials directly to os.environ during a test.
        # Setting each variable records its original state for teardown.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    host_schema._SCHEMA_CACHE.clear()
    provider = QdrantMemoryProvider()
    schema = host_schema.get_provider_config_schema("qdrant-memory")
    if not hasattr(host_schema, "STORAGE_PROVIDER"):
        # Historical hosts do not expose the panel, but the plugin's own
        # configuration methods can still be tested on every platform.
        from qdrant_memory.config_schema import _dashboard_schema

        assert schema is None
        with monkeypatch.context() as patch:
            patch.setattr(host_schema, "STORAGE_PROVIDER", "provider", raising=False)
            schema = _dashboard_schema()
    assert schema is not None
    yield home, provider, schema
    host_schema._SCHEMA_CACHE.clear()


@pytest.fixture
def routes(dashboard, monkeypatch):
    """Load the optional Hermes web router only for tests that exercise it."""
    if not hasattr(host_schema, "STORAGE_PROVIDER"):
        pytest.skip("This Hermes host does not support provider-owned dashboard panels")
    try:
        from hermes_cli.web_routers import memory_providers
    except ModuleNotFoundError as exc:
        if exc.name != "fastapi":
            raise
        pytest.skip("Hermes web router tests require FastAPI")

    _, provider, _ = dashboard
    monkeypatch.setattr(memory_providers, "_provider_instance", lambda schema: provider)
    return memory_providers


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
    if hasattr(host_schema, "STORAGE_PROVIDER"):
        assert module.CONFIG_SCHEMA.name == "qdrant-memory"
        assert module.CONFIG_SCHEMA.storage == "provider"
    else:
        assert module.CONFIG_SCHEMA is None
    assert callable(module.get_config_schema)


def test_dashboard_partial_updates_clearing_and_secrets(dashboard, routes):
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
def test_invalid_dashboard_update_preserves_config_and_secrets(dashboard, routes, update):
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
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-legacy-secret")
    provider.write_config_fields({"collection": "another"}, home)
    assert "api_key" not in json.loads(path.read_text())["qdrant"]


def test_provider_partial_update_and_clear_without_web_router(dashboard):
    """Core dashboard reads and writes work without the optional web dependencies."""
    home, provider, _ = dashboard
    path = write(
        home,
        {
            "qdrant": {"mode": "server", "url": "http://127.0.0.1:6333"},
            "search": {"top_k": 3},
        },
    )
    provider.write_config_fields(
        {"embedding_dimensions": 3, "api_key": "synthetic-direct-secret"}, home
    )
    saved = json.loads(path.read_text())
    assert saved["embedding"]["dimensions"] == 3
    assert saved["search"] == {"top_k": 3}
    assert "synthetic-direct-secret" not in path.read_text()

    provider.write_config_fields({"url": None}, home)
    saved = json.loads(path.read_text())
    assert "url" not in saved["qdrant"]
    assert saved["qdrant"]["mode"] == "server"
    assert "synthetic-direct-secret" not in json.dumps(provider.read_config_fields(home))

    original = path.read_bytes()
    with pytest.raises(ValueError):
        provider.write_config_fields({"embedding_dimensions": 0}, home)
    assert path.read_bytes() == original


def test_catalog_copy_loads_dashboard_schema(tmp_path, monkeypatch):
    """A catalog checkout under the profile plugins directory exposes the panel."""
    if not hasattr(host_schema, "STORAGE_PROVIDER"):
        pytest.skip("This Hermes host does not support provider-owned dashboard panels")
    home = tmp_path / "home"
    plugin = home / "plugins" / "qdrant-memory"
    plugin.mkdir(parents=True)
    for relative in ("__init__.py", "plugin.yaml", "config_schema.py"):
        (plugin / relative).write_bytes((ROOT / relative).read_bytes())
    package = plugin / "qdrant_memory"
    package.mkdir()
    for source in (ROOT / "qdrant_memory").glob("*.py"):
        (package / source.name).write_bytes(source.read_bytes())
    (home / "config.yaml").write_text("plugins:\n  isolation: in_process\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    host_schema._SCHEMA_CACHE.clear()
    try:
        schema = host_schema.get_provider_config_schema("qdrant-memory")
        assert schema is not None
        assert schema.storage == "provider"
        provider = QdrantMemoryProvider()
        path = write(home, {"qdrant": {"mode": "embedded"}, "search": {"top_k": 2}})
        provider.write_config_fields({"collection": "catalog_memory"}, home)
        saved = json.loads(path.read_text())
        assert saved["qdrant"]["collection"] == "catalog_memory"
        assert saved["search"] == {"top_k": 2}
    finally:
        host_schema._SCHEMA_CACHE.clear()


def test_wheel_package_schema_loads_through_host(tmp_path, monkeypatch):
    """A wheel install exposes the package schema when no directory plugin is present."""
    if not hasattr(host_schema, "STORAGE_PROVIDER"):
        pytest.skip("This Hermes host does not support provider-owned dashboard panels")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    host_schema._SCHEMA_CACHE.clear()
    try:
        from plugins.memory import find_provider_dir

        provider_dir = find_provider_dir("qdrant-memory")
        assert provider_dir is not None
        assert (provider_dir / "config_schema.py").is_file()
        schema = host_schema.get_provider_config_schema("qdrant-memory")
        assert schema is not None
        assert schema.name == "qdrant-memory"
        spec = importlib.util.spec_from_file_location(
            "_hermes_memory_config_schema.qdrant-memory",
            provider_dir / "config_schema.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.CONFIG_SCHEMA.storage == "provider"
    finally:
        host_schema._SCHEMA_CACHE.clear()


def test_embedding_change_allowed_when_destination_changes(dashboard):
    """Existing memory can keep its fingerprint when the destination itself changes."""
    home, provider, _ = dashboard
    path = write(home, {"qdrant": {"mode": "embedded"}, "embedding": {"dimensions": 3}})
    ledger = home / "qdrant-memory" / "state.db"
    ledger.parent.mkdir()
    ledger.write_bytes(b"synthetic ledger")
    provider.write_config_fields(
        {
            "embedding_dimensions": 8,
            "mode": "server",
            "url": "http://127.0.0.1:6333",
        },
        home,
    )
    saved = json.loads(path.read_text())
    assert saved["embedding"]["dimensions"] == 8
    assert saved["qdrant"]["mode"] == "server"
    assert ledger.read_bytes() == b"synthetic ledger"
