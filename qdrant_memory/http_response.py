"""Read HTTP bodies without enabling transparent decompression."""

import json

MAX_EMBEDDING_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_OWNER_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_EVENT_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_SHARED_RESPONSE_BYTES = 8 * 1024 * 1024

_DEFAULT_ENCODING_ERROR = "HTTP response uses unsupported content encoding"
_DEFAULT_SIZE_ERROR = "HTTP response exceeds the size limit"
_DEFAULT_JSON_ERROR = "HTTP response is not valid JSON"


def require_identity(response, *, error=_DEFAULT_ENCODING_ERROR):
    """Refuse encoded responses before a client or SDK reads the body."""
    encoding = response.headers.get("content-encoding", "identity")
    if encoding.strip().lower() != "identity":
        raise ValueError(error)


def _sync_chunks(response):
    """Yield raw bytes from a stream or an already buffered custom transport."""
    # Custom transports may supply an already buffered response. The production
    # HTTPX transport yields raw chunks without invoking a content decoder.
    if getattr(response, "is_stream_consumed", False):
        return (response.content,)
    return response.iter_raw()


def read_identity_bytes(
    response,
    *,
    max_bytes,
    encoding_error=_DEFAULT_ENCODING_ERROR,
    size_error=_DEFAULT_SIZE_ERROR,
):
    """Read a bounded, uncompressed HTTP body without decoding content."""
    require_identity(response, error=encoding_error)
    body = bytearray()
    for chunk in _sync_chunks(response):
        if len(chunk) > max_bytes - len(body):
            raise ValueError(size_error)
        body.extend(chunk)
    return bytes(body)


def parse_json(body, *, error=_DEFAULT_JSON_ERROR):
    """Parse JSON without retaining the provider body on the raised error."""
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        pass
    # A JSONDecodeError can retain the entire provider response.
    raise ValueError(error)


def read_identity_json(
    response,
    *,
    max_bytes,
    encoding_error=_DEFAULT_ENCODING_ERROR,
    size_error=_DEFAULT_SIZE_ERROR,
    json_error=_DEFAULT_JSON_ERROR,
):
    """Read a bounded, uncompressed HTTP response before parsing JSON."""
    return parse_json(
        read_identity_bytes(
            response,
            max_bytes=max_bytes,
            encoding_error=encoding_error,
            size_error=size_error,
        ),
        error=json_error,
    )


async def _async_chunks(response):
    """Yield raw bytes from an async stream or an already buffered transport."""
    if getattr(response, "is_stream_consumed", False):
        yield response.content
        return
    async for chunk in response.aiter_raw():
        yield chunk


async def aread_identity_bytes(
    response,
    *,
    max_bytes,
    encoding_error=_DEFAULT_ENCODING_ERROR,
    size_error=_DEFAULT_SIZE_ERROR,
):
    """Read a bounded, uncompressed async HTTP body without decoding content."""
    require_identity(response, error=encoding_error)
    body = bytearray()
    async for chunk in _async_chunks(response):
        if len(chunk) > max_bytes - len(body):
            raise ValueError(size_error)
        body.extend(chunk)
    return bytes(body)


async def aread_identity_json(
    response,
    *,
    max_bytes,
    encoding_error=_DEFAULT_ENCODING_ERROR,
    size_error=_DEFAULT_SIZE_ERROR,
    json_error=_DEFAULT_JSON_ERROR,
):
    """Read a bounded, uncompressed async HTTP response before parsing JSON."""
    return parse_json(
        await aread_identity_bytes(
            response,
            max_bytes=max_bytes,
            encoding_error=encoding_error,
            size_error=size_error,
        ),
        error=json_error,
    )


def iter_identity_raw(response, *, encoding_error=_DEFAULT_ENCODING_ERROR):
    """Yield uncompressed response chunks after rejecting other encodings."""
    require_identity(response, error=encoding_error)
    yield from _sync_chunks(response)


async def aiter_identity_raw(response, *, encoding_error=_DEFAULT_ENCODING_ERROR):
    """Yield uncompressed async response chunks after rejecting other encodings."""
    require_identity(response, error=encoding_error)
    async for chunk in _async_chunks(response):
        yield chunk
