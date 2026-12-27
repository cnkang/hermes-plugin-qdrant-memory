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
