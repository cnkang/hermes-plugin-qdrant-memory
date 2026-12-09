"""Local-only setup evidence. Never construct a service client, ledger, or probe."""

import json
import stat

from .config import load_config
from .version import VERSION


def _native_config(home, *, resolve_secrets):
    """Do not let Hermes's intentional malformed-JSON fallback certify a profile."""
    return load_config(
        home,
        resolve_secrets=resolve_secrets,
        json_reader=lambda path: json.loads(path.read_text(encoding="utf-8-sig")),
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
        (config_loader or _native_config)(home, resolve_secrets=False)
        current = path.lstat()
        if (entry.st_ino, entry.st_size, entry.st_mtime_ns) != (
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
        ):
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
