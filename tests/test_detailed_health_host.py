"""Check detailed diagnostics against Hermes profile configuration."""

import argparse

import pytest

from qdrant_memory import cli


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("qdrant-memory", "selected"),
        ("SYNTH_OTHER_PROVIDER", "other_provider"),
        ("", "builtin_only"),
        ("${SYNTH_PROVIDER}", "unknown"),
    ],
)
def test_native_detailed_health_provider_selection(
    tmp_path, monkeypatch, capsys, provider, expected
):
    """Report the active profile's selection without exposing other provider names."""
    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"mode":"embedded"}}')
    (tmp_path / "config.yaml").write_text(
        f"memory:\n  provider: '{provider}'\nprivate: SYNTH_PRIVATE\n"
    )
    monkeypatch.setattr(cli, "active_home", lambda: tmp_path)
    parser = argparse.ArgumentParser()
    cli.register_cli(parser)
    args = parser.parse_args(["health", "--text"])
    assert args.func(args) == 0
    output = capsys.readouterr().out
    assert f"Provider selection: {expected}" in output
    assert "SYNTH" not in output


def test_native_detailed_health_host_configuration_variants(tmp_path, monkeypatch, caplog):
    """Follow supported host configuration sources without logging private contents."""
    from qdrant_memory.diagnostics import detailed_report

    home = tmp_path / "home"
    home.mkdir()
    target = tmp_path / "dotfiles.yaml"
    target.write_text("memory:\n  provider: qdrant-memory\n")
    try:
        (home / "config.yaml").symlink_to(target)
    except OSError:
        pytest.skip("Symbolic links are unavailable")

    def selection():
        return detailed_report(home)["details"]["provider_selection"]

    assert selection() == "selected"
    monkeypatch.setenv("HERMES_IGNORE_USER_CONFIG", "1")
    assert selection() == "builtin_only"
    monkeypatch.delenv("HERMES_IGNORE_USER_CONFIG")

    target.write_text("memory:\n  provider: ' Default '\n")
    assert selection() == "builtin_only"

    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "config.yaml").write_text("memory: [SYNTH_PRIVATE_MANAGED\n")
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    assert selection() == "unknown"
    assert "SYNTH_PRIVATE_MANAGED" not in caplog.text


def test_native_detailed_health_historical_host(tmp_path, monkeypatch, caplog):
    """Read provider selection on hosts without configuration backends or strict loaders."""
    import sys

    from hermes_cli import managed_scope

    from qdrant_memory.diagnostics import detailed_report

    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("memory:\n  provider: qdrant-memory\n")
    monkeypatch.setitem(sys.modules, "hermes_cli.config_backend", None)

    def legacy_load():
        """Represent a historical loader that logs malformed configuration."""
        pytest.fail("Historical managed loader must not log configuration")

    monkeypatch.setattr(managed_scope, "load_managed_config", legacy_load)
    assert detailed_report(home)["details"]["provider_selection"] == "selected"

    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    (managed / "config.yaml").write_text("memory:\n  provider: other\n")
    assert detailed_report(home)["details"]["provider_selection"] == "other_provider"
    (managed / "config.yaml").write_text("memory: [SYNTH_PRIVATE_MANAGED\n")
    assert detailed_report(home)["details"]["provider_selection"] == "unknown"
    assert "SYNTH_PRIVATE_MANAGED" not in caplog.text


def test_native_detailed_health_config_backend_unavailable_and_real_system_exit(
    tmp_path, monkeypatch
):
    """Catch ConfigBackendUnavailable without swallowing real SystemExit."""
    import sys
    import types

    from qdrant_memory.diagnostics import detailed_report

    class ConfigBackendUnavailable(SystemExit):
        pass

    class FileBackend:
        pass

    backend = types.ModuleType("hermes_cli.config_backend")
    backend.ConfigBackendUnavailable = ConfigBackendUnavailable
    backend.FileBackend = FileBackend
    backend.user_config_ignored = lambda: False
    backend.get_config_backend = FileBackend
    monkeypatch.setitem(sys.modules, "hermes_cli.config_backend", backend)

    home = tmp_path / "home"
    home.mkdir()

    def unavailable():
        raise ConfigBackendUnavailable("backend offline")

    def real_exit():
        raise SystemExit(2)

    backend.get_config_backend = unavailable
    assert detailed_report(home)["details"]["provider_selection"] == "unknown"

    backend.get_config_backend = real_exit
    with pytest.raises(SystemExit) as excinfo:
        detailed_report(home)
    assert excinfo.value.code == 2
