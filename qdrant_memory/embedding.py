"""Ollama and OpenAI-compatible embeddings; no LLM credential handling."""

import math
from typing import Protocol

from .config import embedding_config, fingerprint, secret, validate_url
from .http_response import MAX_EMBEDDING_RESPONSE_BYTES, read_identity_json

_MAX_EMBEDDING_RESPONSE_BYTES = MAX_EMBEDDING_RESPONSE_BYTES


class EmbeddingProvider(Protocol):
    """Describe a pipeline with explicit dimensions, identity and embedding methods."""

    dimensions: int
    fingerprint: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed documents in input order using the declared pipeline."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed one retrieval query using the same pipeline identity."""
        ...


def validate_vectors(vectors, count, dimensions):
    """Reject count, dimension, nonfinite-value and zero-vector mismatches."""
    if not isinstance(vectors, list) or len(vectors) != count:
        raise ValueError("Embedding response count mismatch")
    for vector in vectors:
        if not isinstance(vector, list) or len(vector) != dimensions:
            raise ValueError("Embedding dimension mismatch")
        if not all(isinstance(v, (float, int)) and math.isfinite(v) for v in vector) or not any(
            vector
        ):
            raise ValueError("Invalid embedding vector")
    return vectors


class HTTPEmbeddingProvider:
    """Adapt Ollama and OpenAI-compatible HTTP APIs to one strict embedding contract."""

    def __init__(self, cfg, client=None, *, secret_reader=None):
        """Bind the pipeline identity and create or accept an owned HTTP client."""
        from .http_profile import client_module

        reader = secret if secret_reader is None else secret_reader
        key = cfg.get("api_key") or reader(cfg.get("api_key_env", "EMBEDDING_API_KEY"))
        # Memory text is private content: a non-loopback endpoint must use TLS even
        # when no credential is attached. Loopback HTTP stays supported.
        validate_url(cfg["base_url"], api_key=key, require_tls=True)
        self.cfg = cfg
        self.dimensions = int(cfg["dimensions"])
        self.fingerprint = fingerprint(cfg)
        self.client = client or client_module().Client(
            timeout=cfg["timeout_seconds"],
            headers={"Authorization": f"Bearer {key}"} if key else {},
        )

    def _embed(self, texts):
        """Request embeddings and validate input order and vector shape."""
        base = self.cfg["base_url"].rstrip("/")
        body = {"model": self.cfg["model"], "input": texts}
        if self.cfg["provider"] == "ollama":
            url = base + "/api/embed"
            # Reject provider-side silent truncation of durable facts.
            body["truncate"] = False
        else:
            url = base + ("/embeddings" if base.endswith("/v1") else "/v1/embeddings")
            if self.cfg.get("send_dimensions"):
                body["dimensions"] = self.dimensions
        with self.client.stream(
            "POST",
            url,
            json=body,
            headers={"Accept-Encoding": "identity"},
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            data = read_identity_json(
                response,
                max_bytes=_MAX_EMBEDDING_RESPONSE_BYTES,
                encoding_error="Provider response uses unsupported content encoding",
                size_error="Provider response exceeds the size limit",
                json_error="Provider response is not valid JSON",
            )
        if self.cfg["provider"] == "ollama":
            vectors = data["embeddings"]
        else:
            # Providers may reorder batches; validate indices before pairing facts and vectors.
            entries = sorted(data["data"], key=lambda item: item["index"])
            if [item["index"] for item in entries] != list(range(len(texts))):
                raise ValueError("Embedding response indices mismatch")
            vectors = [item["embedding"] for item in entries]
        return validate_vectors(vectors, len(texts), self.dimensions)

    def embed_documents(self, texts):
        """Embed documents in bounded batches with the configured document prefix."""
        prefix = self.cfg.get("document_instruction", "")
        result = []
        for start in range(0, len(texts), int(self.cfg["batch_size"])):
            result.extend(
                self._embed(
                    [prefix + t for t in texts[start : start + int(self.cfg["batch_size"])]]
                )
            )
        return result

    def embed_query(self, text):
        """Embed a query with its configured retrieval instruction prefix."""
        return self._embed([self.cfg.get("query_instruction", "") + text])[0]

    def close(self):
        """Close the HTTP client owned by this adapter."""
        self.client.close()


def build_embedder(ctx, cfg, *, secret_reader=None):
    """Use a compatible host facade or the explicit HTTP fallback."""
    if cfg["embedding"]["mode"] == "inherit":
        host = getattr(ctx, "embedding", None)
        if host is not None:
            # Future facade must explicitly advertise its pipeline identity.
            if not all(
                hasattr(host, k)
                for k in ("dimensions", "fingerprint", "embed_documents", "embed_query")
            ):
                raise ValueError("Host embedding facade does not satisfy the plugin contract")
            return host
    selected = embedding_config(cfg)
    if selected["provider"] == "fastembed":
        from .local_embedding import LocalEmbeddingProvider

        return LocalEmbeddingProvider(selected)
    return HTTPEmbeddingProvider(selected, secret_reader=secret_reader)
