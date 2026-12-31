"""Exercise the standalone CLI and the shared native registration without a live profile."""

import argparse
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from qdrant_memory import cli, standalone


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(
    ("contents", "status", "configured", "code"),
    [
        (None, "degraded", "not_run", 0),
        ('{"qdrant":{"mode":"cloud","url":"https://example.test"}}', "degraded", "not_run", 0),
        ('{"qdrant":{"mode":"server","url":"http://example.test"}}', "degraded", "not_run", 0),
        ('{"qdrant":{"mode":"server","url":"http://localhost:6333"}}', "configured", "pass", 0),
        ("{}", "degraded", "not_run", 0),
        ('{"unknown": 1}', "degraded", "not_run", 0),
        ('{"qdrant":{"unused":1}}', "degraded", "not_run", 0),
        ('{"qdrant":{"mode":"embedded"}}', "configured", "pass", 0),
        ('{"qdrant":{"path":"~SYNTH_NO_SUCH_USER_193/cache"}}', "blocked", "fail", 1),
        ('{"qdrant":{"path":"relative/cache"}}', "configured", "pass", 0),
        (
            json.dumps({"qdrant": {"path": os.path.abspath("synthetic-cache")}}),
            "configured",
            "pass",
            0,
        ),
        ('{"qdrant":{"path":[]}}', "blocked", "fail", 1),
        ('{"qdrant":{"path":1}}', "blocked", "fail", 1),
        ('{"qdrant":{"path":{}}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"server","url":"file:///data"}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"cloud","url":"http://example.test"}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"server","url":"http://user@localhost"}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"server","url":"http://"}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"server","url":"http://bad host"}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"server","url":"http://localhost:zzz"}}', "blocked", "fail", 1),
        ('{"qdrant":{"mode":"server","url":"https://example.test:6333"}}', "configured", "pass", 0),
        (
            '{"qdrant":{"mode":"cloud","api_key_env":"SYNTH_PRIVATE_NAME"}}',
            "degraded",
            "not_run",
            0,
        ),
        ('{"schema_version":28374}', "blocked", "fail", 1),
        ('{"SYNTH_PRIVATE_NAME":', "blocked", "fail", 1),
        ('{"embedding":[]}', "blocked", "fail", 1),
    ],
)
def test_health_cli(tmp_path, capsys, monkeypatch, native, contents, status, configured, code):
    """Offline means no destination I/O, and no higher-level readiness claim."""
    home = tmp_path / "profile"
    if os.name == "nt" and contents and "~SYNTH_NO_SUCH_USER_193/" in contents:
        # Prevent Windows from guessing a sibling directory for an unknown user.
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.setenv("USERNAME", "fixture-user")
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
    assert report["reason"]
    assert report["next_step"]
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
    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"mode":"embedded"}}')
    calls = []

    def probe(home, *, resolve_secrets, json_reader):
        from qdrant_memory.config import validated_settings

        cfg = validated_settings(json_reader(None))
        calls.append((home, resolve_secrets))
        return cfg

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
        from qdrant_memory.config import validated_settings

        return validated_settings(json_reader(path))

    assert (
        cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path, config_loader=replace)[
            "status"
        ]
        == "blocked"
    )


def test_health_missing_snapshot_cannot_validate_defaults(tmp_path):
    """A loader that fell back to defaults must not report configured."""
    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"mode":"embedded"}}')
    result = cli.run(
        argparse.Namespace(qdrant_command="health"),
        home=tmp_path,
        config_loader=lambda *a, **kw: {},
    )
    assert result["status"] == "blocked"


def test_health_compares_timestamps_within_same_stat_surface(tmp_path, monkeypatch):
    """Identical file identity need not mean identical path/handle change timestamps."""
    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"mode":"embedded"}}')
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


@pytest.mark.parametrize("invalid", [None, {}, [], {"schema_version": 1}])
def test_health_rejects_invalid_loader_return(tmp_path, invalid):
    """Consuming a snapshot alone is not evidence of valid configuration."""
    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"mode":"embedded"}}')

    def loader(home, *, resolve_secrets, json_reader):
        json_reader(None)
        return invalid

    assert (
        cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path, config_loader=loader)[
            "status"
        ]
        == "blocked"
    )


def test_health_rejects_incomparable_loader_keys(tmp_path):
    """A loader dropping a required key while adding an extra key must stay blocked."""
    from qdrant_memory.config import DEFAULTS

    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"mode":"embedded"}}')
    missing_key = next(iter(DEFAULTS))
    incomparable = {k: v for k, v in DEFAULTS.items() if k != missing_key}
    incomparable["unexpected_extra_key"] = True

    def loader(home, *, resolve_secrets, json_reader):
        json_reader(None)
        return incomparable

    assert (
        cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path, config_loader=loader)[
            "status"
        ]
        == "blocked"
    )


def test_health_converts_cache_expand_failure_to_redacted_block(tmp_path, monkeypatch):
    """An unavailable home expansion must not escape the health JSON contract."""
    from pathlib import Path

    from qdrant_memory.local_model import DIMENSIONS, MODEL_NAME

    cache = "~SYNTH_PRIVATE_NAME/cache"
    (tmp_path / "qdrant-memory.json").write_text(
        json.dumps(
            {
                "embedding": {
                    "provider": "fastembed",
                    "model": MODEL_NAME,
                    "dimensions": DIMENSIONS,
                    "model_cache_dir": cache,
                }
            }
        )
    )
    expand = Path.expanduser

    def expanduser(path):
        if path.as_posix() == cache:
            raise RuntimeError("SYNTH_PRIVATE_NAME")
        return expand(path)

    monkeypatch.setattr(Path, "expanduser", expanduser)
    report = cli.run(argparse.Namespace(qdrant_command="health"), home=tmp_path)
    assert report["status"] == "blocked"
    assert report["ok"] is False
    assert "SYNTH_PRIVATE_NAME" not in json.dumps(report)


def test_module_entrypoint_matches_console_health(tmp_path):
    """Running the module must not validate a normalized path instead of raw JSON."""
    (tmp_path / "qdrant-memory.json").write_text('{"qdrant":{"path":[]}}')
    result = subprocess.run(
        [sys.executable, "-m", "qdrant_memory.standalone", "--home", str(tmp_path), "health"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["status"] == "blocked"
