"""Real-Hermes host reproduction separating A/B/C/D/E revocation categories (NC094/NC095).

Exercises the real Hermes ``agent.turn_context._stamp_api_content_sidecar`` and
``agent.turn_context.build_api_messages`` codepaths together with
``MemoryManager``, ``QdrantMemoryProvider``, and ``NativeOwner`` (no ``requests``
dependency required, zero skipped assertions).
"""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from qdrant_memory.provider import QdrantMemoryProvider


def _write_policy(policy_path: Path, token: str, *, revoked: bool) -> None:
    """Write a private device-grant policy for NativeOwner."""
    policy = {
        "clients": [
            {
                "principal": "native-repro",
                "owner_id": "alice",
                "space_id": "hermes-private",
                "logical_agent_id": "main",
                "device_id": "device-1",
                "permission": "write",
                "visibility": "private",
                "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "revoked": revoked,
            }
        ]
    }
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    policy_path.chmod(0o600)


class _TinyEmbedder:
    """Deterministic lexical embedder with zero network calls."""

    dimensions = 4
    fingerprint = "sha256:tiny-phase4"

    def __init__(self) -> None:
        """Initialize recorded query calls."""
        self.query_calls: list[str] = []

    def _vec(self, text: str) -> list[float]:
        low = text.lower()
        return [
            1.0 if "brook" in low or "editor" in low else 0.0,
            1.0 if "neovim" in low else 0.0,
            0.1,
            0.1,
        ]

    def embed_documents(self, texts):
        """Embed document texts deterministically."""
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        """Record and embed a query text deterministically."""
        self.query_calls.append(text)
        return self._vec(text)

    def identity(self):
        """Return stable synthetic pipeline identity."""
        return {"provider": "fixture", "model": "tiny-phase4", "dimensions": 4}


def _host_agent_stub(session_id: str):
    """Build the minimal attribute surface required by Hermes turn_context helpers."""
    return SimpleNamespace(
        session_id=session_id,
        api_mode="chat_completions",
        provider="custom",
        base_url="",
        model="fixture-chat",
        _session_db=None,
        _current_turn_timestamp=1700000000.0,
        _current_turn_staged=None,
        _copy_reasoning_content_for_api=lambda _src, _dst: None,
        _should_sanitize_tool_calls=lambda: False,
        _sanitize_tool_calls_for_strict_api=lambda *_args, **_kwargs: None,
        ephemeral_system_prompt="",
        _context_compressor=None,
        context_compressor=None,
        _memory_note_superseded=False,
    )


@pytest.mark.parametrize("same_session_after_prepare", [True, False])
def test_real_hermes_turn_context_separates_a_b_c_d_e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_session_after_prepare: bool
):
    """Verify post-revoke A/B/C stay 0 while Hermes api_content replay causes D/E in NC095."""
    turn_context = pytest.importorskip("agent.turn_context")
    from agent.memory_manager import MemoryManager

    token = "synthetic-phase4-owner-token-1234567890"
    home = tmp_path / "hermes-home"
    home.mkdir()
    policy = home / "owner-policy.json"
    _write_policy(policy, token, revoked=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("QM_PHASE4_REPRO_TOKEN", token)

    cfg = {
        "qdrant": {"mode": "embedded", "path": str(home / "qdrant"), "collection": "phase4_repro"},
        "embedding": {
            "provider": "openai-compatible",
            "model": "tiny-phase4",
            "dimensions": 4,
            "distance": "Cosine",
            "base_url": "http://127.0.0.1:1/v1",
            "api_key_env": None,
        },
        "scope": {"user_id": "alice", "agent_id": "main"},
        "search": {
            "top_k": 4,
            "current_turn": {"enabled": True, "timeout_seconds": 1.0, "min_score": 0.35},
        },
        "native_owner": {
            "enabled": True,
            "policy": str(policy),
            "port": 0,
            "private_token_env": "QM_PHASE4_REPRO_TOKEN",
        },
    }
    embedder = _TinyEmbedder()
    provider = QdrantMemoryProvider(
        plugin_context=SimpleNamespace(llm=None), overrides=cfg, embedder=embedder
    )
    manager = MemoryManager()
    manager.add_provider(provider)
    try:
        manager.initialize_all(session_id="nc095-s2", hermes_home=str(home), user_id="alice")
        add_result = json.loads(
            provider.handle_tool_call(
                "qdrant_memory_add",
                {"text": "Brook preferred editor is Neovim.", "request_id": "req-nc095-add-1"},
            )
        )
        assert "error" not in add_result

        agent = _host_agent_stub("nc095-s2")
        history: list[dict] = []
        if same_session_after_prepare:
            # NC095 step 2: authorized prepare turn runs real Hermes prefetch + sidecar stamp.
            recall_t0 = manager.prefetch_all(
                "Let's discuss the Brook preferred editor.", session_id="nc095-s2"
            )
            assert "Brook preferred editor is Neovim." in recall_t0
            turn0_user = {"role": "user", "content": "Let's discuss the Brook preferred editor."}
            history = [turn0_user]
            turn_context._stamp_api_content_sidecar(
                agent,
                history,
                0,
                recall_t0,
                "",
                preflight_compressed=False,
            )
            history.append({"role": "assistant", "content": "Understood."})

        # Operator revokes the NativeOwner grant externally.
        _write_policy(policy, token, revoked=True)
        embedder.query_calls.clear()

        # Categories A & B: post-revoke provider calls must not query DB or return cache.
        post_revoke_recall = manager.prefetch_all(
            "What is the Brook preferred editor?", session_id="nc095-s2"
        )
        cat_a_db_queries = list(embedder.query_calls)
        cat_b_cache_delivery = post_revoke_recall

        # Turn 1 (NC095 step 4 / NC094 step 4): build real Hermes wire request.
        turn1_user = {"role": "user", "content": "What is the Brook preferred editor?"}
        messages = [*history, turn1_user]
        build_kwargs = {
            "current_turn_user_idx": len(messages) - 1,
            "ext_prefetch_cache": post_revoke_recall,
            "plugin_user_context": "",
            "active_system_prompt": "Reply only from the conversation and recalled memory.",
        }
        if "moa_config" in inspect.signature(turn_context.build_api_messages).parameters:
            build_kwargs["moa_config"] = None
        try:
            api_messages, _system = turn_context.build_api_messages(agent, messages, **build_kwargs)
        except ModuleNotFoundError as exc:
            if exc.name == "concurrent_log_handler":
                pytest.skip("Hermes Windows logging dependency concurrent_log_handler unavailable")
            raise
        user_wire = [m for m in api_messages if m.get("role") == "user"]
        cat_c_new_injection = "Brook preferred editor is Neovim." in str(
            user_wire[-1].get("content", "")
        )
        cat_d_prior_history = any(
            "Brook preferred editor is Neovim." in str(m.get("content", "")) for m in user_wire[:-1]
        )
        # Category E: deterministic answerer reads all wire messages.
        cat_e_answer_disclosure = any(
            "Brook preferred editor is Neovim." in str(m.get("content", "")) for m in user_wire
        )

        assert cat_a_db_queries == []
        assert cat_b_cache_delivery == ""
        assert cat_c_new_injection is False
        if same_session_after_prepare:
            assert "api_content" in history[0]
            assert "Brook preferred editor is Neovim." in history[0]["api_content"]
            assert cat_d_prior_history is True
            assert cat_e_answer_disclosure is True
        else:
            assert cat_d_prior_history is False
            assert cat_e_answer_disclosure is False
    finally:
        manager.shutdown_all()
