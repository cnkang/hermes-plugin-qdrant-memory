"""Verify detailed offline diagnostics preserve profile data and privacy."""

import argparse
import json

import pytest

from qdrant_memory import cli, standalone
from qdrant_memory.config import ledger_namespace
from qdrant_memory.diagnostics import detailed_report
from qdrant_memory.ledger import Ledger


def _profile(tmp_path):
    """Create a disposable standalone profile with one committed and one pending item."""
    home = tmp_path / "profiles" / "work"
    home.mkdir(parents=True)
    (home / "qdrant-memory.json").write_text(json.dumps({"qdrant": {"mode": "embedded"}}))
    cfg = standalone.load_standalone_config(home, resolve_secrets=False)
    return home, cfg, ledger_namespace(cfg)


def _seed(home, namespace):
    """Create synthetic ledger records containing private markers."""
    ledger = Ledger(home, namespace)
    ledger.db.execute(
        "INSERT INTO events(event_id,payload_json,status,collection) VALUES(?,?,?,?)",
        ("event", "SYNTH_PRIVATE_MEMORY", "PENDING", namespace),
    )
    ledger.db.execute(
        "INSERT INTO operations(idempotency_key,point_id,action,payload_json,status,"
        "committed_at,collection) VALUES(?,?,?,?,?,?,?)",
        (
            "write",
            "point",
            "UPSERT",
            "SYNTH_PRIVATE_MEMORY",
            "COMMITTED",
            "2026-12-27T01:00:00+00:00",
            namespace,
        ),
    )
    ledger.db.execute(
        "INSERT INTO operations(idempotency_key,point_id,action,payload_json,status,"
        "last_error,collection) VALUES(?,?,?,?,?,?,?)",
        (
            "failed",
            "other",
            "UPSERT",
            "{}",
            "FAILED",
            json.dumps({"type": "ReadTimeout", "message": "SYNTH_PRIVATE_ERROR"}),
            namespace,
        ),
    )
    ledger.db.commit()
    return ledger


def _files(home):
    """Snapshot file names and database contents for read-only assertions."""
    return {
        str(path.relative_to(home)): path.read_bytes()
        for path in sorted(home.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("active", [False, True])
def test_detailed_health_reads_closed_and_active_ledger(tmp_path, capsys, active):
    """Include WAL contents and leave the profile unchanged."""
    home, _, namespace = _profile(tmp_path)
    ledger = _seed(home, namespace)
    if not active:
        ledger.close()
    try:
        before = _files(home)
        assert standalone.main(["--home", str(home), "health", "--details"]) == 0
        output = capsys.readouterr().out
        report = json.loads(output)
        details = report["details"]
        assert details["profile"] == "work"
        assert details["ledger"]["events"] == {"PENDING": 1}
        assert details["ledger"]["operations"] == {"COMMITTED": 1, "FAILED": 1}
        assert details["ledger"]["last_committed_write"] == "2026-12-27T01:00:00+00:00"
        assert details["ledger"]["outstanding_error_types"] == ["ReadTimeout"]
        assert {f["code"] for f in details["findings"]} >= {
            "extraction_pending",
            "background_failures",
        }
        assert standalone.main(["--home", str(home), "health", "--text"]) == 0
        text = capsys.readouterr().out
        assert "Pending: 1 event(s)" in text
        assert "SYNTH_PRIVATE" not in output + text
        assert str(home) not in output + text
        if not active:
            assert _files(home) == before
        else:
            assert set(_files(home)) == set(before)
    finally:
        if active:
            ledger.close()


def test_detailed_health_does_not_create_missing_profile(tmp_path):
    """A missing profile remains absent after a detailed check."""
    home = tmp_path / "absent"
    report = detailed_report(home, config_loader=standalone.load_standalone_config)
    assert not home.exists()
    assert report["details"]["ledger"]["state"] == "missing"


def test_error_type_rejects_non_ascii_characters():
    """Only ASCII exception identifiers are reported from stored failure JSON."""
    from qdrant_memory.diagnostics import _error_type

    assert _error_type(json.dumps({"type": "ReadTimeout_1"})) == "ReadTimeout_1"
    assert _error_type(json.dumps({"type": "Err٢"})) == "unknown"
    assert _error_type(json.dumps({"type": "Err_α"})) == "unknown"


def test_detailed_health_detects_destination_and_recovery(tmp_path):
    """Report another destination's history and block on interrupted recovery."""
    home, _, namespace = _profile(tmp_path)
    ledger = _seed(home, "previous-destination")
    ledger.db.execute("CREATE TABLE qdrant_reset_intents(collection TEXT PRIMARY KEY)")
    ledger.db.execute("INSERT INTO qdrant_reset_intents VALUES(?)", (namespace,))
    ledger.db.commit()
    ledger.close()
    report = detailed_report(home, config_loader=standalone.load_standalone_config)
    assert report["ok"] is False
    assert report["details"]["ledger"]["other_destinations_recorded"] is True
    assert report["details"]["ledger"]["pending_recovery"] == ["reset"]
    assert report["details"]["ledger"]["events"] == {}


def test_detailed_health_embedded_collection_metadata(tmp_path):
    """Detect incompatible embedded dimensions without opening Qdrant."""
    home, cfg, _ = _profile(tmp_path)
    from pathlib import Path

    storage = Path(cfg["qdrant"]["path"])
    storage.mkdir(parents=True)
    (storage / "meta.json").write_text(
        json.dumps(
            {
                "collections": {
                    cfg["qdrant"]["collection"]: {
                        "vectors": {"dense": {"size": 3, "distance": "Cosine"}}
                    }
                }
            }
        )
    )
    report = detailed_report(home, config_loader=standalone.load_standalone_config)
    assert report["details"]["collection"] == {
        "state": "incompatible",
        "fingerprint": "not_checked",
    }
    assert report["ok"] is False


def test_detailed_health_rejects_symlink_ledger(tmp_path):
    """Do not inspect a ledger reached through a substituted symbolic link."""
    home, _, namespace = _profile(tmp_path)
    other = tmp_path / "other"
    Ledger(other, namespace).close()
    (home / "qdrant-memory").mkdir()
    try:
        (home / "qdrant-memory" / "state.db").symlink_to(other / "qdrant-memory" / "state.db")
    except OSError:
        pytest.skip("Symbolic links are unavailable")
    report = detailed_report(home, config_loader=standalone.load_standalone_config)
    assert report["details"]["ledger"]["state"] == "unavailable"
    assert report["ok"] is False


def test_detailed_health_invalid_and_unresolved_settings(tmp_path, capsys, monkeypatch):
    """Keep invalid settings and unresolved remote credentials private."""
    home, _, _ = _profile(tmp_path)
    settings = home / "qdrant-memory.json"
    settings.write_text('{"qdrant":{"mode":"cloud"}}')
    monkeypatch.setenv("QDRANT_URL", "https://SYNTH_PRIVATE.example")
    report = detailed_report(home, config_loader=standalone.load_standalone_config)
    assert report["details"]["ledger"]["state"] == "destination_unresolved"
    settings.write_text('{"SYNTH_PRIVATE":')
    parser = argparse.ArgumentParser()
    cli.register_cli(parser)
    monkeypatch.setattr(cli, "active_home", lambda: home)
    args = parser.parse_args(["health", "--text"])
    assert args.func(args) == 1
    output = capsys.readouterr().out
    assert "blocked" in output
    assert "SYNTH_PRIVATE" not in output


def test_detailed_health_reports_shared_work_and_latest_write(tmp_path):
    """Include unresolved shared receipts and compare fractional timestamps correctly."""
    home, _, namespace = _profile(tmp_path)
    ledger = _seed(home, namespace)
    ledger.db.execute(
        "INSERT INTO operations(idempotency_key,point_id,action,payload_json,status,"
        "committed_at,collection) VALUES(?,?,?,?,?,?,?)",
        (
            "later",
            "later-point",
            "UPSERT",
            "{}",
            "COMMITTED",
            "2026-12-27T01:00:00.500000Z",
            namespace,
        ),
    )
    ledger.db.execute(
        "UPDATE operations SET committed_at='2026-12-27T01:00:00Z' WHERE idempotency_key='write'"
    )
    ledger.db.execute("CREATE TABLE shared_requests_v1(collection TEXT, done INTEGER)")
    ledger.db.execute("INSERT INTO shared_requests_v1 VALUES(?,0)", (namespace,))
    ledger.db.commit()
    ledger.close()
    report = detailed_report(home, config_loader=standalone.load_standalone_config)
    details = report["details"]
    assert details["ledger"]["last_committed_write"] == "2026-12-27T01:00:00.500000+00:00"
    assert details["ledger"]["pending_shared"]["shared_requests"] == 1
    assert "shared_work_pending" in {f["code"] for f in details["findings"]}


def test_detailed_health_utc_offsets_quarantined_ops_and_other_recovery_tables(tmp_path, capsys):
    """Compare timestamps as UTC instants, summarize all ledger states, and spot recovery tables."""
    home, _, namespace = _profile(tmp_path)
    ledger = _seed(home, namespace)
    ledger.db.execute(
        "UPDATE operations SET committed_at='2026-12-27T01:00:00Z' WHERE idempotency_key='write'"
    )
    ledger.db.execute(
        "INSERT INTO operations(idempotency_key,point_id,action,payload_json,status,"
        "committed_at,collection) VALUES(?,?,?,?,?,?,?)",
        (
            "offset-later",
            "offset-point",
            "UPSERT",
            "{}",
            "COMMITTED",
            "2026-12-27T00:30:00-01:00",
            namespace,
        ),
    )
    ledger.db.execute(
        "INSERT INTO events(event_id,payload_json,status,collection) VALUES(?,?,?,?)",
        ("cancelled", "{}", "CANCELLED", namespace),
    )
    ledger.db.execute(
        "INSERT INTO operations(idempotency_key,point_id,action,payload_json,status,"
        "collection) VALUES(?,?,?,?,?,?)",
        ("quarantined-op", "q-point", "UPSERT", "{}", "QUARANTINED", namespace),
    )
    ledger.db.execute("CREATE TABLE shared_requests_v1(collection TEXT, done INTEGER)")
    ledger.db.execute("INSERT INTO shared_requests_v1 VALUES(?,0)", (namespace,))
    ledger.db.execute("CREATE TABLE qdrant_scope_deletes(collection TEXT PRIMARY KEY)")
    ledger.db.execute("INSERT INTO qdrant_scope_deletes VALUES(?)", ("other-collection",))
    ledger.db.commit()
    ledger.close()

    assert standalone.main(["--home", str(home), "health", "--details"]) == 0
    details = json.loads(capsys.readouterr().out)["details"]
    assert details["ledger"]["last_committed_write"] == "2026-12-27T01:30:00+00:00"
    assert details["ledger"]["events"]["CANCELLED"] == 1
    assert details["ledger"]["operations"]["QUARANTINED"] == 1
    assert details["ledger"]["other_destinations_recorded"] is True

    assert standalone.main(["--home", str(home), "health", "--text"]) == 0
    text = capsys.readouterr().out
    assert "Failed: 1; quarantined: 1" in text
    assert "Cancelled: 1" in text
    assert "Pending shared: 1 shared request(s), 0 Owner receipt(s)" in text


@pytest.mark.parametrize("entry", ["standalone", "hermes"])
def test_detailed_health_text_handles_broken_pipe_quietly(tmp_path, entry):
    """Redirect stdout on closed pipes so neither CLI prints shutdown tracebacks."""
    import subprocess
    import sys

    home, _, _ = _profile(tmp_path)
    if entry == "standalone":
        code = (
            "import os, sys; "
            "from qdrant_memory import standalone; "
            "r, w = os.pipe(); os.close(r); os.dup2(w, 1); os.close(w); "
            f"raise SystemExit(standalone.main(['--home', {str(home)!r}, 'health', '--text']))"
        )
    else:
        code = (
            "import argparse, os; from pathlib import Path; "
            "from qdrant_memory import cli; "
            f"cli.active_home = lambda: Path({str(home)!r}); "
            "p = argparse.ArgumentParser(); cli.register_cli(p); "
            "r, w = os.pipe(); os.close(r); os.dup2(w, 1); os.close(w); "
            "raise SystemExit(cli.main(p.parse_args(['health', '--text'])))"
        )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
