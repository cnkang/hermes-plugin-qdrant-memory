"""Shared HTTP response helpers bound identity-encoded bodies."""

import asyncio

import pytest

from qdrant_memory.http_response import (
    aread_identity_json,
    read_identity_bytes,
    read_identity_json,
    require_identity,
)


class Headers(dict):
    """Provide the header lookup used by HTTPX responses."""

    def get(self, key, default=None):
        """Look up a header without requiring a real HTTPX Headers object."""
        return super().get(key, default)


class SyncResponse:
    """Stand in for a streamed HTTPX response."""

    def __init__(self, chunks, *, encoding=None, consumed=False):
        """Record whether the helper reads past the size limit."""
        self._chunks = list(chunks)
        self.headers = Headers()
        if encoding is not None:
            self.headers["content-encoding"] = encoding
        self.is_stream_consumed = consumed
        self.content = b"".join(self._chunks)
        self.reads = 0

    def iter_raw(self):
        """Yield raw chunks and count reads."""
        for chunk in self._chunks:
            self.reads += 1
            yield chunk


class AsyncResponse:
    """Stand in for a streamed async HTTPX response."""

    def __init__(self, chunks, *, encoding=None):
        """Record whether the helper reads past the size limit."""
        self._chunks = list(chunks)
        self.headers = Headers()
        if encoding is not None:
            self.headers["content-encoding"] = encoding
        self.is_stream_consumed = False
        self.reads = 0

    async def aiter_raw(self):
        """Yield raw chunks and count reads."""
        for chunk in self._chunks:
            self.reads += 1
            yield chunk


def test_require_identity_rejects_gzip_before_reading():
    """Encoded responses fail before any body iterator runs."""
    response = SyncResponse([b"{}"], encoding="gzip")
    with pytest.raises(ValueError, match="content encoding"):
        require_identity(response)
    assert response.reads == 0


def test_read_identity_bytes_stops_at_the_limit():
    """The helper stops after the chunk that crosses the byte cap."""
    response = SyncResponse([b"1234", b"5", b"unread"])
    with pytest.raises(ValueError, match="size limit"):
        read_identity_bytes(response, max_bytes=4)
    assert response.reads == 2


def test_read_identity_json_hides_invalid_provider_bodies():
    """Invalid JSON raises a fixed error without a decoder context chain."""
    response = SyncResponse([b"not-json"])
    with pytest.raises(ValueError, match="not valid JSON") as caught:
        read_identity_json(response, max_bytes=32)
    assert caught.value.__context__ is None


def test_async_json_reader_matches_the_sync_policy():
    """Async lifecycle receipts use the same encoding and size rules."""
    response = AsyncResponse([b'{"ok":', b"true}"])
    assert asyncio.run(aread_identity_json(response, max_bytes=32)) == {"ok": True}

    encoded = AsyncResponse([b"{}"], encoding="gzip")
    with pytest.raises(ValueError, match="content encoding"):
        asyncio.run(aread_identity_json(encoded, max_bytes=32))
    assert encoded.reads == 0
