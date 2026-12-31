"""Optional bounded recall driven by the current user question."""

import hashlib
import logging
import math
import time
from threading import Event

from .context_budget import PRIVATE_MIXED_CHARS, fit_records
from .recall_status import RenderedContext
from .retry import safe_error

logger = logging.getLogger(__name__)

FOLLOWUPS = frozenset(
    {"为什么当时没有采用它？", "why was that?", "why did we do that?", "why?", "为什么？"}
)
DEFAULT_TIMEOUT = 0.5
MAX_TIMEOUT = 2.0


def normalized(query):
    """Normalize whitespace and case for exact query reuse."""
    return " ".join(str(query or "").casefold().split())


def query_digest(query):
    """Retain a fixed-size identifier instead of another copy of the user's question."""
    return hashlib.sha256(normalized(query).encode()).hexdigest()


class RecallCache(tuple):
    """Keep the existing three-element cache contract and bind it to its query."""

    def __new__(cls, scope, private, revision, query):
        """Create a cache entry associated with one normalized query."""
        entry = super().__new__(cls, (scope, private, revision))
        entry.query_digest = query_digest(query)
        return entry


def settings(provider):
    """Return enabled current-turn settings, leaving absent configuration disabled."""
    cfg = getattr(provider, "cfg", None) or {}
    value = cfg.get("search", {}).get("current_turn")
    return value if isinstance(value, dict) and value.get("enabled") is True else None


def validate_current_turn(cfg):
    """Require an explicit relevance threshold and a bounded foreground wait."""
    value = cfg["search"].get("current_turn")
    if value is None:
        return
    if not isinstance(value, dict) or set(value) - {"enabled", "timeout_seconds", "min_score"}:
        raise ValueError("Invalid search.current_turn settings")
    enabled = value.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("search.current_turn.enabled must be a boolean")
    timeout = value.get("timeout_seconds", DEFAULT_TIMEOUT)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or not 0 < timeout <= MAX_TIMEOUT
    ):
        raise ValueError("search.current_turn.timeout_seconds must be greater than 0 and at most 2")
    threshold = value.get("min_score")
    if (threshold is not None or enabled) and (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or not -1 <= threshold <= 1
    ):
        raise ValueError("search.current_turn requires min_score between -1 and 1")
    if enabled:
        from .config import embedding_config

        if embedding_config(cfg)["distance"] != "Cosine":
            raise ValueError("search.current_turn requires Cosine distance")


def render(hits, options, top_k):
    """Render only records meeting the operator's absolute and relative relevance limits."""
    hits = list(hits)
    if hits:
        best = hits[0].score
        hits = [
            hit
            for hit in hits
            if hit.score is not None
            and math.isfinite(hit.score)
            and hit.score >= options["min_score"]
            and hit.score >= best - 0.15
        ]
    records = tuple("- " + hit.payload["text"] for hit in hits[:top_k])
    return (
        RenderedContext("\n".join(records), len(records)),
        fit_records(records, max_chars=PRIVATE_MIXED_CHARS, separator="\n"),
    )


class SearchAttempt:
    """Hold one bounded search and prevent a timed-out worker from publishing."""

    def __init__(self):
        """Initialize completion and cancellation state."""
        self.done = Event()
        self.cancelled = False
        self.result = ("", "")


def _cache_is_reusable(cached, scope, revision, query):
    """Return whether a cached recall entry matches the current scope, revision, and query."""
    return (
        cached is not None
        and cached[0] == scope
        and cached[2] == revision
        and (
            getattr(cached, "query_digest", None) == query_digest(query)
            or normalized(query) in FOLLOWUPS
        )
    )


def _search_under_lock(provider, snapshot, query, options, deadline, attempt):
    """Run one store search while holding the runtime lock without blocking writers."""
    _, _, scope, _, runtime, _ = snapshot
    if not runtime.lock.acquire(blocking=False):
        return None
    try:
        with provider._condition:
            if (
                attempt.cancelled
                or time.monotonic() >= deadline
                or not provider._recall_still_valid(*snapshot)
            ):
                return None
        hits = runtime.store.search(query, scope)
        return render(hits, options, runtime.cfg["search"]["top_k"])
    finally:
        runtime.lock.release()


def _execute_search_attempt(provider, snapshot, query, options, deadline, attempt):
    """Search without closing or replacing the single writer and fence publication."""
    session, native, scope, _, _, revision = snapshot
    result = ("", "")
    try:
        if (native is not None and not native.can_read(scope)) or time.monotonic() >= deadline:
            return
        rendered = _search_under_lock(provider, snapshot, query, options, deadline, attempt)
        if rendered is None:
            return
        result = rendered
        if native is not None and not native.can_read(scope):
            result = ("", "")
            return
        with provider._condition:
            if (
                not attempt.cancelled
                and time.monotonic() <= deadline
                and provider._recall_still_valid(*snapshot)
            ):
                provider._cache[session] = RecallCache(scope, result, revision, query)
            else:
                result = ("", "")
    except Exception as exc:
        result = ("", "")
        logger.warning("qdrant-memory current recall failure %s", safe_error(exc))
    finally:
        with provider._condition:
            attempt.result = result
            if getattr(provider, "_current_recall", None) is attempt:
                provider._current_recall = None
            attempt.done.set()
            provider._condition.notify_all()


def _acquire_recall_slot(provider, snapshot, deadline, attempt):
    """Wait until no other current-turn recall is active and reserve the slot."""
    session, _, _, generation, _, _ = snapshot
    with provider._condition:
        # A first turn may precede any queued prefetch. Register its generation so
        # switching sessions invalidates this in-flight search as well.
        provider._generations.setdefault(session, generation)
        while getattr(provider, "_current_recall", None) is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not provider._recall_still_valid(*snapshot):
                return False
            provider._condition.wait(remaining)
        if time.monotonic() >= deadline or not provider._recall_still_valid(*snapshot):
            return False
        provider._current_recall = attempt
        return True


def _await_recall_result(provider, snapshot, deadline, attempt):
    """Wait up to deadline for attempt and re-verify read authorization before returning."""
    _, native, scope, _, _, _ = snapshot
    completed = attempt.done.wait(max(0.0, deadline - time.monotonic()))
    with provider._condition:
        if not completed:
            attempt.cancelled = True
            return "", ""
        result = attempt.result
    if result[0] and native is not None:
        try:
            if not native.can_read(scope):
                return "", ""
        except Exception:
            return "", ""
    with provider._condition:
        if not provider._recall_still_valid(*snapshot):
            return "", ""
    return result


def deliver(provider, snapshot, query, options):
    """Reuse a matching valid cache or perform one bounded, authorized current search."""
    from agent.memory_provider import spawn_context_thread

    session, _, scope, _, _, revision = snapshot
    deadline = time.monotonic() + options.get("timeout_seconds", DEFAULT_TIMEOUT)
    with provider._condition:
        if not provider._recall_still_valid(*snapshot):
            return "", ""
        reusable = _cache_is_reusable(provider._cache.get(session), scope, revision, query)
    if reusable:
        return provider._private_prefetch(snapshot)
    if not normalized(query):
        return "", ""

    attempt = SearchAttempt()
    if not _acquire_recall_slot(provider, snapshot, deadline, attempt):
        return "", ""
    try:
        thread = spawn_context_thread(
            lambda: _execute_search_attempt(provider, snapshot, query, options, deadline, attempt),
            name="qdrant-memory-current-recall",
        )
        thread.start()
    except Exception as exc:
        with provider._condition:
            provider._current_recall = None
            provider._condition.notify_all()
        logger.warning("qdrant-memory current recall could not start %s", safe_error(exc))
        return "", ""
    return _await_recall_result(provider, snapshot, deadline, attempt)
