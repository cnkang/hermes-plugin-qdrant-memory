"""Exercise the standalone CLI and the shared native registration without a live profile."""

import argparse
import json
import os
from types import SimpleNamespace

import pytest

from qdrant_memory import cli, standalone


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(
    ("contents", "status", "configured", "code"),
    [
        (None, "degraded", "not_run", 0),
        ("{}", "configured", "pass", 0),
        ('{"qdrant":{"mode":"cloud","api_key_env":"SYNTH_PRIVATE_NAME"}}', "configured", "pass", 0),
        ('{"schema_version":28374}', "blocked", "fail", 1),
        ('{"SYNTH_PRIVATE_NAME":', "blocked", "fail", 1),
        ('{"embedding":[]}', "blocked", "fail", 1),
    ],
)
def test_health_cli(tmp_path, capsys, monkeypatch, native, contents, status, configured, code):
    """Offline means no destination I/O, and no higher-level readiness claim."""
    home = tmp_path / "profile"
    if contents is not None:
        home.mkdir()
        (home / "qdrant-memory.json").write_text(contents)
    monkeypatch.setenv("SYNTH_PRIVATE_NAME", "SYNTH_SECRET_VALUE")
    monkeypatch.setattr(cli, "_check_recovery", lambda *_: pytest.fail("opened recovery"))
    monkeypatch.setattr(cli, "_open_embedder", lambda *_: pytest.fail("opened embedding service"))
    if native:
        parser = argparse.ArgumentParser()
        cli.register_cli(parser)
        args = parser.parse_args(["health"])
        monkeypatch.setattr(cli, "active_home", lambda: home)
        assert args.func(args) == code
    else:
        assert standalone.main(["--home", str(home), "health"]) == code
    out, err = capsys.readouterr()
    assert "SYNTH" not in out + err
    report = json.loads(out)
    assert report["ok"] == (code == 0)
    assert report["status"] == status
    assert report["checks"] == {
        "installed": "pass",
        "configured": configured,
        "connected": "not_run",
        "verified": "not_run",
    }
    assert report["reason"] and report["next_step"]
    if contents is None:
        assert not home.exists()
    else:
        assert list(home.iterdir()) == [home / "qdrant-memory.json"]
        assert (home / "qdrant-memory.json").read_text() == contents


def test_health_rejects_nonregular_sidecar(tmp_path):
    """An operator must inspect special config paths separately; never open them."""
    (tmp_path / "qdrant-memory.json").mkdir()
    result = cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path)
    assert result["status"] == "blocked"


def test_health_explicitly_disables_secret_resolution(tmp_path):
    """Never read scoped credentials to provide an offline assessment."""
    (tmp_path / "qdrant-memory.json").write_text("{}")
    calls = []

    def probe(home, *, resolve_secrets, json_reader):
        assert json_reader(None) == {}
        calls.append((home, resolve_secrets))

    result = cli.run(
        argparse.Namespace(qdrant_command="health"), home=tmp_path, config_loader=probe
    )
    assert calls == [(tmp_path, False)]
    assert result["status"] == "configured"


def test_health_size_cap(tmp_path):
    """Reject oversized settings without inspecting contents."""
    (tmp_path / "qdrant-memory.json").write_bytes(b" " * (1024 * 1024) + b"{}")
    assert (
        cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path)["status"] == "blocked"
    )


def test_health_rejects_changed_snapshot(tmp_path):
    """Even a valid replacement cannot certify the previously read profile."""
    path = tmp_path / "qdrant-memory.json"
    path.write_text("{}")

    def replace(home, *, resolve_secrets, json_reader):
        alt = home / "other"
        alt.write_text("{}")
        alt.replace(path)
        assert json_reader(path) == {}

    assert (
        cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path, config_loader=replace)[
            "status"
        ]
        == "blocked"
    )


def test_health_missing_snapshot_cannot_validate_defaults(tmp_path):
    """A loader that fell back to defaults must not report configured."""
    (tmp_path / "qdrant-memory.json").write_text("{}")
    result = cli.run(
        argparse.Namespace(qdrant_command="health"),
        home=tmp_path,
        config_loader=lambda *a, **kw: {},
    )
    assert result["status"] == "blocked"


def test_health_compares_timestamps_within_same_stat_surface(tmp_path, monkeypatch):
    """Identical file identity need not mean identical path/handle change timestamps."""
    (tmp_path / "qdrant-memory.json").write_text("{}")
    original = os.fstat

    def handle_stat(fd):
        entry = original(fd)
        fields = {
            name: getattr(entry, name)
            for name in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
        }
        fields["st_ctime_ns"] += 100
        return SimpleNamespace(**fields)

    monkeypatch.setattr(os, "fstat", handle_stat)
    assert (
        cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path)["status"]
        == "configured"
    )
