"""Explicit first-party HTTP transport for the isolated stdio session."""

from contextlib import contextmanager
from contextvars import ContextVar
from types import ModuleType

_stdio_transport: ContextVar[ModuleType | None] = ContextVar("stdio_http_transport", default=None)


def client_module():
    """Return the session transport, or the unchanged native/legacy HTTPX default."""
    selected = _stdio_transport.get()
    if selected is not None:
        return selected
    import httpx

    return httpx


@contextmanager
def isolated_stdio_transport(module: ModuleType):
    """Scope the explicit opt-in to the server and its AnyIO worker contexts."""
    token = _stdio_transport.set(module)
    try:
        yield
    finally:
        _stdio_transport.reset(token)
