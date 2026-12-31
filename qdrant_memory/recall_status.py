"""Content-free tracking of the memories returned by foreground recall."""

import sys
import threading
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


_PREFETCH_CALL_SITES = (
    ("agent.memory_manager", "_prefetch_provider", "MemoryManager._prefetch_provider"),
    ("agent.memory_manager.prefetch", "_call", "ProviderPrefetch._call"),
)
_PREFETCH_RUN_SITES = (
    ("agent.memory_manager", "MemoryManager._prefetch_provider.<locals>._run", False),
    ("agent.memory_manager.prefetch", "ProviderPrefetch._call.<locals>._run", True),
)


def _is_prefetch_call_frame(frame) -> bool:
    """Return whether a frame is a supported Hermes prefetch caller."""
    code = frame.f_code
    module = frame.f_globals.get("__name__")
    return any(
        module == mod and code.co_name == name and code.co_qualname == qual
        for mod, name, qual in _PREFETCH_CALL_SITES
    )


def _historical_manager(provider) -> Any:
    """Find the historical manager waiting for the current prefetch thread."""
    current = threading.current_thread()
    frames = sys._current_frames()
    caller = None
    try:
        for caller in frames.values():
            frame = caller
            try:
                while frame is not None:
                    if _is_prefetch_call_frame(frame):
                        local = frame.f_locals
                        if local.get("provider") is provider and local.get("thread") is current:
                            return local.get("self")
                    previous = frame.f_back
                    frame = previous
            finally:
                del frame
    finally:
        # Release references to other threads' frames.
        caller = None
        frames.clear()
    return None


def _manager_waiting_for(target, thread) -> bool:
    """Return whether this manager or ProviderPrefetch is still blocked on thread."""
    frames = sys._current_frames()
    caller = None
    try:
        for caller in frames.values():
            frame = caller
            try:
                while frame is not None:
                    if _is_prefetch_call_frame(frame):
                        local = frame.f_locals
                        if local.get("self") is target and local.get("thread") is thread:
                            return True
                    previous = frame.f_back
                    frame = previous
            finally:
                del frame
    finally:
        # Release references to other threads' frames.
        caller = None
        frames.clear()
    return False


def host_still_waiting(manager) -> bool:
    """Return whether the manager or ProviderPrefetch is still waiting for this thread."""
    try:
        return _manager_waiting_for(manager, threading.current_thread())
    except Exception:
        # A missed wait must not hide a result the host already accepted.
        return True


def _match_prefetch_run_frame(frame):
    """Return whether a frame matches a supported prefetch runner, or None."""
    code = frame.f_code
    if code.co_name != "_run":
        return None
    module = frame.f_globals.get("__name__")
    for mod, qual, is_prefetch_obj in _PREFETCH_RUN_SITES:
        if code.co_qualname == qual and module == mod:
            return is_prefetch_obj
    return None


def _prefetch_deadline(target, local, matched):
    """Read the host prefetch deadline or compute one from its timeout."""
    gate = getattr(target, "gate", None) if matched else getattr(target, "_PREFETCH_GATE", None)
    calls = getattr(gate, "calls", {})
    entry = calls.get(local.get("key"), {}).get(local.get("thread"))
    if isinstance(entry, tuple) and len(entry) == 2:
        return entry[1]
    timeout = (
        getattr(target, "timeout", None)
        if matched
        else getattr(target, "_external_prefetch_timeout", None)
    )
    if isinstance(timeout, (int, float)):
        # Historical hosts expose only the timeout duration.
        # The manager's join started before this call, so the
        # finish path also checks whether that wait is still open.
        return time.monotonic() + timeout
    return None


def _prefetch_spill_limit(target, matched):
    """Read the active spill character limit configured on a prefetch host."""
    spill = (
        getattr(target, "spill_config", None)
        if matched
        else getattr(target, "_external_prefetch_spill_config", None)
    )
    if isinstance(spill, dict) and spill.get("enabled", True):
        value = spill.get("max_chars")
        if isinstance(value, int) and value > 0:
            return value
    return None


def _extract_host_limits(provider, frame, matched):
    """Copy deadline, spill limit, and wait target from a matched runner frame."""
    local = frame.f_locals
    target = local.get("self")
    if target is None and local.get("provider") is provider:
        target = _historical_manager(provider)
    if local.get("provider") is not provider or target is None:
        return None, None, None
    return (
        _prefetch_deadline(target, local, matched),
        _prefetch_spill_limit(target, matched),
        target,
    )


def host_limits(provider) -> tuple[float | None, int | None, Any]:
    """Read the calling Hermes prefetch deadline, spill limit, and wait target.

    Hermes does not notify providers when it abandons a prefetch or spills its
    output. Only numeric limits and the wait target object are copied; the host
    frame and its contents are not retained. Direct calls and unrecognized
    hosts use no additional limits.
    """
    frame = sys._getframe(1)
    try:
        for _ in range(6):
            if frame is None:
                break
            matched = _match_prefetch_run_frame(frame)
            if matched is not None:
                return _extract_host_limits(provider, frame, matched)
            frame = frame.f_back
        return None, None, None
    except Exception:
        # Indicator metadata must never prevent the underlying recall.
        return None, None, None
    finally:
        del frame


@dataclass(eq=False)
class RecallAttempt:
    """Metadata for one foreground prefetch, without queries or memory text."""

    session: Any
    deadline: float | None = None
    spill_limit: int | None = None
    host_manager: Any = None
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
            abandoned = attempt.host_manager is not None and not host_still_waiting(
                attempt.host_manager
            )
            if (
                count is None
                or abandoned
                or (attempt.deadline is not None and time.monotonic() >= attempt.deadline)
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


def caller_can_read_status(home) -> bool:
    """Verify that the current caller belongs to the provider's profile."""
    if home is None:
        return False
    try:
        from agent.memory_caller_scope import bound_scope, caller_scope
    except ModuleNotFoundError as exc:
        if exc.name != "agent.memory_caller_scope":
            raise
    else:
        return caller_scope(bound_scope(home), "recall_status") is not None

    # Historical hosts provide RecallStatus and profile context, but predate
    # the dedicated caller-scope helper.
    from agent.secret_scope import current_secret_scope_home, is_multiplex_active
    from hermes_constants import get_hermes_home, get_hermes_home_override, hermes_home_key

    override = get_hermes_home_override()
    secret_home = current_secret_scope_home()
    callers = [value for value in (override, secret_home) if value]
    if not callers:
        if is_multiplex_active():
            return False
        callers = [get_hermes_home()]
    expected = hermes_home_key(home)
    return all(hermes_home_key(value) == expected for value in callers)
