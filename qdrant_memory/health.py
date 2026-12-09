"""Local-only setup evidence. Never construct a service client, ledger, or probe."""

import json
import os
import stat

from .config import load_config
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
            entry = path.lstat()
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
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        with os.fdopen(os.open(path, flags), "rb") as stream:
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

        (config_loader or load_config)(home, resolve_secrets=False, json_reader=read_snapshot)
        if not consumed or _stamp(entry) != _stamp(path.lstat()):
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
