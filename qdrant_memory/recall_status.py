"""Content-free tracking of the memories returned by foreground recall."""

import sys
import time
from dataclasses import dataclass
from threading import Lock
from typing import Any


class RenderedContext(str):
    """Rendered memory text carrying the number of complete records."""

    count: int

    def __new__(cls, text: str, count: int):
        """Create rendered text with its exact record count."""
        result = super().__new__(cls, text)
        result.count = count
        return result


def record_count(text: str) -> int | None:
    """Return the recorded count, or None when nonempty text has no count metadata."""
    if not text:
        return 0
    if isinstance(text, RenderedContext):
        return text.count
    return None


def host_limits(provider) -> tuple[float | None, int | None]:
    """Read the calling Hermes manager's deadline and spill limit when available.

    Hermes does not notify providers when it abandons a prefetch or spills its
    output. Only numeric limits are copied; the host frame and its contents are
    not retained. Direct calls and unrecognized hosts use no additional limits.
    """
    frame = sys._getframe(1)
    try:
        for _ in range(6):
            if frame is None:
                break
            code = frame.f_code
            if (
                code.co_name == "_run"
                and code.co_qualname == "MemoryManager._prefetch_provider.<locals>._run"
                and frame.f_globals.get("__name__") == "agent.memory_manager"
            ):
                local = frame.f_locals
                manager = local.get("self")
                if local.get("provider") is not provider or manager is None:
                    return None, None
                deadline = None
                gate = getattr(manager, "_PREFETCH_GATE", None)
                calls = getattr(gate, "calls", {})
                entry = calls.get(local.get("key"), {}).get(local.get("thread"))
                if isinstance(entry, tuple) and len(entry) == 2:
                    deadline = entry[1]
                else:
                    timeout = getattr(manager, "_external_prefetch_timeout", None)
                    if isinstance(timeout, (int, float)):
                        deadline = time.monotonic() + timeout
                spill = getattr(manager, "_external_prefetch_spill_config", None)
                limit = None
                if isinstance(spill, dict) and spill.get("enabled", True):
                    value = spill.get("max_chars")
                    if isinstance(value, int) and value > 0:
                        limit = value
                return deadline, limit
            frame = frame.f_back
        return None, None
    except Exception:
        # Indicator metadata must never prevent the underlying recall.
        return None, None
    finally:
        del frame


@dataclass(eq=False)
class RecallAttempt:
    """Metadata for one foreground prefetch, without queries or memory text."""

    session: Any
    deadline: float | None = None
    spill_limit: int | None = None
    scope: Any = None
    count: int | None = None
    completed: bool = False
    snapshot: Any = None
    native: Any = None


class RecallTracker:
    """Keep only the most recently started foreground recall for one provider."""

    def __init__(self):
        """Create an empty tracker with a lock independent of storage operations."""
        self._lock = Lock()
        self._current: RecallAttempt | None = None

    def begin(self, attempt: RecallAttempt) -> None:
        """Replace and clear any previous recall indicator."""
        with self._lock:
            self._current = attempt

    def clear(self) -> None:
        """Clear the indicator and prevent in-flight calls from publishing it."""
        with self._lock:
            self._current = None

    def fail(self, attempt: RecallAttempt) -> None:
        """Clear a failed attempt unless a newer attempt replaced it."""
        with self._lock:
            if self._current is attempt:
                self._current = None

    def finish(self, attempt: RecallAttempt, count: int | None) -> None:
        """Publish a completed attempt if it is current and met the host deadline."""
        with self._lock:
            if self._current is not attempt:
                return
            if count is None or (
                attempt.deadline is not None and time.monotonic() >= attempt.deadline
            ):
                self._current = None
                return
            attempt.count = count
            attempt.completed = True

    def current(self) -> RecallAttempt | None:
        """Return the latest completed attempt, if any."""
        with self._lock:
            attempt = self._current
            return attempt if attempt is not None and attempt.completed else None
