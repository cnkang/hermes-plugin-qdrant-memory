"""Provider adapters enforce response limits at their HTTP boundary."""

import httpx2
import pytest

from qdrant_memory import embedding, owner_llm
from qdrant_memory.config import DEFAULTS


class ObservedStream(httpx2.SyncByteStream):
    """Record reads and close calls without a network or large fixture."""

    def __init__(self, chunks):
        """Initialize a synthetic stream."""
        self.chunks = chunks
        self.reads = 0
        self.closed = False

    def __iter__(self):
        """Yield each chunk and count reads."""
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    def close(self):
        """Record resource closure."""
        self.closed = True


@pytest.fixture(params=["embedding", "owner"])
def provider(request):
    """Supply a real adapter, its successful response and expected payload."""
    if request.param == "embedding":
        return (
            embedding,
            "_MAX_EMBEDDING_RESPONSE_BYTES",
            b'{"embeddings":[[1,2]]}',
            [1, 2],
        )
    return (
        owner_llm,
        "_MAX_OWNER_RESPONSE_BYTES",
        b'{"choices":[{"message":{"content":"{}"}}]}',
        {},
    )


def _call(module, transport):
    """Exercise the production request path with an isolated transport."""
    with httpx2.Client(transport=transport, follow_redirects=True) as client:
        if module is embedding:
            cfg = {**DEFAULTS["embedding"], "base_url": "https://example.invalid", "dimensions": 2}
            return embedding.HTTPEmbeddingProvider(
                cfg, client, secret_reader=lambda _: None
            ).embed_query("synthetic")
        llm = owner_llm.OwnerLLM(
            {
                "mode": "override",
                "provider": "openai-compatible",
                "base_url": "https://example.invalid",
                "model": "fixture",
                "api_key_env": "",
            }
        )
        llm.close()
        llm.client = client
        return llm.complete_structured(instructions="", input={}, json_schema={}).parsed


@pytest.mark.parametrize(
    "encoding,scenario",
    [
        (None, "exact"),
        (" Identity ", "exact"),
        (None, "over"),
        ("gzip", "encoding"),
        ("identity, gzip", "encoding"),
        (None, "status"),
        (None, "invalid"),
    ],
)
def test_provider_checks_encoding_and_caps_stream(provider, monkeypatch, encoding, scenario):
    """Check both HTTP entry points, safe failures, and response closure."""
    module, limit, payload, expected = provider
    monkeypatch.setattr(module, limit, len(payload))
    status = 307 if scenario == "status" else 200
    chunks = {
        "over": [payload, b" ", b"unread"],
        "invalid": [b"synthetic-invalid"],
    }.get(scenario, [payload[:2], payload[2:]])
    stream = ObservedStream(chunks)
    requests = []

    def respond(request):
        assert request.headers["accept-encoding"] == "identity"
        requests.append(request)
        headers = {"location": "https://other.invalid/"} if status == 307 else {}
        if encoding is not None:
            headers["content-encoding"] = encoding
        return httpx2.Response(status, stream=stream, headers=headers)

    transport = httpx2.MockTransport(respond)
    if scenario == "exact":
        assert _call(module, transport) == expected
        assert stream.reads == 2
    elif scenario == "status":
        error = httpx2.HTTPStatusError if module is embedding else owner_llm.OwnerProviderStatus
        with pytest.raises(error):
            _call(module, transport)
        assert stream.reads == 0
    else:
        reason, reads = {
            "over": ("size limit", 2),
            "encoding": ("content encoding", 0),
            "invalid": ("not valid JSON", 1),
        }[scenario]
        with pytest.raises(ValueError, match=reason) as caught:
            _call(module, transport)
        assert caught.value.__context__ is None
        assert stream.reads == reads
    assert len(requests) == 1
    assert stream.closed
