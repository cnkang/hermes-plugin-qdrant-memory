"""Local-only setup evidence. Never construct a service client, ledger, or probe."""

import json
import os
import stat

from .config import validated_settings
from .version import VERSION


def _stamp(entry):
    return (
        entry.st_dev,
        entry.st_ino,
        entry.st_mode,
        entry.st_size,
        entry.st_mtime_ns,
        entry.st_ctime_ns,
    )


def _open_settings(path):
    if os.name == "nt":
        from .windows_files import open_read

        return open_read(path)
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)


def _entry(path):
    if os.name != "nt":
        return path.lstat()
    # On Windows lstat of the leaf alone can traverse a directory junction.
    with os.fdopen(_open_settings(path), "rb") as stream:
        return os.fstat(stream.fileno())


def _validate_snapshot(home, config_loader, reader):
    if config_loader is not None:
        from .standalone import STANDALONE_DEFAULTS, load_standalone_config

        if config_loader is not load_standalone_config:
            return config_loader(home, resolve_secrets=False, json_reader=reader)
        return validated_settings(reader(None), defaults=STANDALONE_DEFAULTS)
    return validated_settings(reader(None))


def offline_report(home, *, config_loader=None):
    """Report only observed local evidence, never echo configuration or exceptions."""
    result = {
        "schema_version": 1,
        "runtime_version": VERSION,
        "mode": "offline",
        "ok": True,
        "checks": {
            "installed": "pass",
            "configured": "not_run",
            "connected": "not_run",
            "verified": "not_run",
        },
    }
    path = home / "qdrant-memory.json"
    try:
        try:
            entry = _entry(path)
        except FileNotFoundError:
            result.update(
                status="degraded",
                reason="implicit_defaults",
                next_step="Confirm the selected profile; no explicit settings file was found. "
                "Do not initialize or switch a provider without approval.",
            )
            return result
        if not stat.S_ISREG(entry.st_mode):
            raise ValueError("Not a regular settings file")
        limit = 1024 * 1024
        with os.fdopen(_open_settings(path), "rb") as stream:
            opened = os.fstat(stream.fileno())
            # Path and descriptor stat metadata may be represented differently
            # on Windows. Compare identity across APIs; compare change stamps
            # only against another sample from the same API.
            if (
                not os.path.samestat(opened, entry)
                or not stat.S_ISREG(opened.st_mode)
                or opened.st_size != entry.st_size
                or opened.st_size > limit
            ):
                raise ValueError("Settings changed or too large")
            data = stream.read(limit + 1)
            if len(data) != entry.st_size or _stamp(os.fstat(stream.fileno())) != _stamp(opened):
                raise ValueError("Settings changed while reading")
        consumed = False

        def read_snapshot(_path):
            nonlocal consumed
            consumed = True
            return json.loads(data.decode("utf-8" if config_loader else "utf-8-sig"))

        _validate_snapshot(home, config_loader, read_snapshot)
        if not consumed or _stamp(entry) != _stamp(_entry(path)):
            raise ValueError("Settings changed during inspection")
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        RecursionError,
        OverflowError,
    ):
        result["checks"]["configured"] = "fail"
        result.update(
            ok=False,
            status="blocked",
            reason="settings_unreadable_or_invalid",
            next_step="Check the selected profile and repair its settings; do not reset storage.",
        )
        return result
    result["checks"]["configured"] = "pass"
    result.update(
        status="configured",
        reason="explicit_settings_valid_offline",
        next_step="Confirm the host selects this profile. With separate authorization, run "
        "doctor to check connectivity, then test a synthetic save and blind recall in a new session.",
    )
    return result
