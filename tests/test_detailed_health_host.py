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
