"""Read provider JSON without enabling transparent decompression."""

import json


def read_identity_json(response, *, max_bytes):
    """Read a bounded, uncompressed HTTP response before parsing JSON."""
    encoding = response.headers.get("content-encoding", "identity")
    if encoding.strip().lower() != "identity":
        raise ValueError("Provider response uses unsupported content encoding")

    body = bytearray()
    # Custom transports may supply an already buffered response. The production
    # HTTPX2 transport yields raw chunks without invoking a content decoder.
    chunks = (response.content,) if response.is_stream_consumed else response.iter_raw()
    for chunk in chunks:
        if len(chunk) > max_bytes - len(body):
            raise ValueError("Provider response exceeds the size limit")
        body.extend(chunk)
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        pass
    # A JSONDecodeError can retain the entire provider response.
    raise ValueError("Provider response is not valid JSON")
