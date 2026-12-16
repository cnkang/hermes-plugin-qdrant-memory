"""Verify credential refusal across actual mocked-service and durable boundaries."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from qdrant_memory.credential_detector import CREDENTIAL_REJECTED, CredentialContentError
from qdrant_memory.models import Scope, payload, point_id
from qdrant_memory.owner_lifecycle import OwnerLifecycle
from qdrant_memory.remote_client import RemoteRequestNotSent, call_remote, send_event
from qdrant_memory.shared_service import SharedOwner
from qdrant_memory.shared_state import SharedRecoveryRequiredError
from qdrant_memory.tools import dispatch

from .helpers import LLM, SHARED_URL, runtime
from .standalone.test_device_grants import grant
from .test_credential_detector import DIGITALOCEAN_FIXTURE, SENDGRID_FIXTURE, SLACK_APP_FIXTURE
from .test_provider import provider

CANARY = "QmemFixture-Only-7351"
SECRET = f'Database password is "{CANARY}".'
SCOPE = Scope("synthetic", "audit")


@pytest.fixture
def service(tmp_path):
    """Open an in-memory Qdrant destination with real disposable SQLite WAL."""
    rt = runtime(tmp_path)
    yield rt
    rt.store.close()
    rt.ledger.close()


def _assert_absent(ledger):
    """Check logical records and the test database/WAL without printing payloads."""
    dumped = "\n".join(ledger.db.iterdump()).encode()
    assert CANARY.encode() not in dumped
    for _, name, file in ledger.db.execute("PRAGMA database_list"):
        if name == "main":
            for path in (Path(file), Path(f"{file}-wal")):
                if path.is_file():
                    assert CANARY.encode() not in path.read_bytes()


def test_private_and_shared_mutations_are_rejected_before_plans(service, monkeypatch, caplog):
    """Exercise exact private dispatch, Owner auth, receipts and outbound embedding."""
    saved = dispatch(service, "qdrant_memory_add", {"text": "Use cats."}, SCOPE, "test")
    token = "t" * 40
    owner = SharedOwner(service, [grant(token, "mac")])
    shared = owner.call(token, "qdrant_memory_add", {"text": "Use dogs.", "request_id": "safe"})

    def unexpected_embedding(_texts):
        raise AssertionError("Rejected input reached embedding")

    monkeypatch.setattr(service.store.embedder, "embed_documents", unexpected_embedding)
    monkeypatch.setattr(service.store.embedder, "embed_query", unexpected_embedding)
    for method, args in [
        ("qdrant_memory_search", {"query": SECRET}),
        ("qdrant_memory_search", {"query": SLACK_APP_FIXTURE}),
        ("qdrant_memory_search", {"query": "deployment note", "category": SENDGRID_FIXTURE}),
        ("qdrant_memory_add", {"text": SECRET}),
        ("qdrant_memory_add", {"text": SENDGRID_FIXTURE}),
        ("qdrant_memory_add", {"text": DIGITALOCEAN_FIXTURE}),
        ("qdrant_memory_update", {"id": saved["id"], "text": SECRET}),
    ]:
        with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
            dispatch(service, method, args, SCOPE, "test")
    for method, args in [
        ("qdrant_memory_search", {"query": SLACK_APP_FIXTURE}),
        ("qdrant_memory_add", {"text": DIGITALOCEAN_FIXTURE, "request_id": "v1-refused"}),
        ("qdrant_memory_add", {"text": SENDGRID_FIXTURE, "request_id": "provider-refused"}),
        ("qdrant_memory_add", {"text": SECRET, "request_id": "refused"}),
        (
            "qdrant_memory_update",
            {
                "text": SECRET,
                "id": shared["id"],
                "request_id": "update",
                "expected_version": shared["version"],
            },
        ),
    ]:
        with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
            owner.call(token, method, args)
    # No receipt was taken and both original payload boundaries remain intact.
    assert service.ledger.db.execute("SELECT COUNT(*) FROM shared_requests_v1").fetchone()[0] == 1
    assert service.store.get(saved["id"], SCOPE).payload["text"] == "Use cats."
    assert service.store.count() == 2
    assert CANARY not in caplog.text
    for value in (SLACK_APP_FIXTURE, SENDGRID_FIXTURE, DIGITALOCEAN_FIXTURE):
        assert value not in caplog.text
        assert value not in "\n".join(service.ledger.db.iterdump())
    _assert_absent(service.ledger)


def test_provider_declines_raw_turns_and_prefetch_and_preserves_clean_events(tmp_path, monkeypatch):
    """Verify asynchronous native admission and outbound extraction instrumentation."""
    llm = LLM()
    p = provider(tmp_path, llm=llm)
    try:
        queries = []
        search = p.store.search

        def record_search(query, *args, **kwargs):
            queries.append(query)
            return search(query, *args, **kwargs)

        monkeypatch.setattr(p.store, "search", record_search)
        p.sync_turn(SECRET, "Understood")
        p.queue_prefetch(SECRET)
        assert p.wait_idle()
        assert not queries
        p.queue_prefetch("Prefer cats.")
        p.on_memory_write("add", "memory", SECRET)
        with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
            p.on_pre_compress([{"role": "user", "content": SECRET}], require_checkpoint=True)
        assert p.wait_idle()
        assert queries == ["Prefer cats."]
        assert not llm.calls
        assert p.store.count() == 0
        assert not p.ledger.rows("events", status="COMMITTED")
        _assert_absent(p.ledger)
        p.sync_turn("Prefer cats.", "Understood")
        assert p.wait_idle()
        assert llm.calls
        assert p.store.count() == 1
    finally:
        p.shutdown()


def test_candidates_and_owner_receipts_are_screened(service, monkeypatch):
    """A raw Owner event is declined and generated credentials do not reach preparation."""
    token = "t" * 40
    owner = SharedOwner(service, [grant(token, "mac")])
    lifecycle = OwnerLifecycle(owner)
    raw = {
        "event_id": "rejected",
        "session_id": "test",
        "kind": "turn_completed",
        "user": SECRET,
        "assistant": "ack",
    }
    with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED):
        lifecycle.submit(token, raw)
    assert service.ledger.db.execute("SELECT COUNT(*) FROM owner_events_v1").fetchone()[0] == 0
    monkeypatch.setattr(
        service.extractor,
        "extract",
        lambda _: [
            {"text": SECRET, "category": ["project"]},
            {"text": "Cats are preferred.", "category": ["preferences"]},
        ],
    )
    safe = {**raw, "event_id": "safe", "user": "Prefer cats."}
    assert lifecycle.submit(token, safe)["status"] == "COMMITTED"
    assert [point.payload["text"] for point in service.store.scroll()] == ["Cats are preferred."]
    _assert_absent(service.ledger)


def test_remote_requests_are_declined_before_http_client_construction(monkeypatch):
    """Verify real remote admission rejects contaminated arguments before transport."""
    from qdrant_memory import remote_client

    def unexpected_transport(*args, **kwargs):
        raise AssertionError("Rejected input reached remote transport")

    monkeypatch.setattr(remote_client.httpx2, "AsyncClient", unexpected_transport)
    monkeypatch.setattr(remote_client, "_event_request", unexpected_transport)
    with pytest.raises(RemoteRequestNotSent, match=CREDENTIAL_REJECTED):
        asyncio.run(
            call_remote(
                "https://memory.test/mcp",
                "t" * 40,
                "qdrant_memory_add",
                {"text": SECRET, "request_id": "remote-test"},
            )
        )
    with pytest.raises(RemoteRequestNotSent, match=CREDENTIAL_REJECTED):
        asyncio.run(
            call_remote(
                "https://memory.test/mcp",
                "t" * 40,
                "qdrant_memory_search",
                {"query": SLACK_APP_FIXTURE},
            )
        )
    with pytest.raises(RemoteRequestNotSent, match=CREDENTIAL_REJECTED):
        asyncio.run(send_event("https://memory.test/mcp", "t" * 40, {"user": SECRET}))


def test_shared_client_search_screening_matches_private_tools(monkeypatch):
    """Shared Client search refusal must precede HTTP and avoid credential logs."""
    from qdrant_memory import shared_client
    from qdrant_memory.shared_client import call as shared_call

    def unexpected_client(*_args, **_kwargs):
        raise AssertionError("Rejected Shared Client search reached HTTP")

    monkeypatch.setattr(shared_client.httpx2, "Client", unexpected_client)
    for query in (SECRET, SLACK_APP_FIXTURE, SENDGRID_FIXTURE):
        with pytest.raises(CredentialContentError, match=CREDENTIAL_REJECTED) as raised:
            shared_call(SHARED_URL, "t" * 40, "qdrant_memory_search", {"query": query})
        assert query not in str(raised.value)
        assert CANARY not in str(raised.value)


@pytest.mark.parametrize("fenced", [False, True])
def test_legacy_recovery_does_not_embed_or_rewrite_pending_payloads(service, monkeypatch, fenced):
    """Simulate admission by the previous implementation without changing a real profile."""
    event = {
        "kind": "turn",
        "source": "conversation",
        "session_id": "legacy",
        "scope": SCOPE.as_dict(),
        "user": SECRET,
        "assistant": "ack",
    }
    identifier = point_id(SCOPE, "manual_tool", "legacy-op")
    with monkeypatch.context() as legacy:
        legacy.setattr(service.ledger, "require_credential_free", lambda _: None)
        event_id = service.ledger.enqueue_event(event)
        op_id = service.ledger.enqueue_operation(
            identifier, "UPSERT", payload(SECRET, SCOPE, "manual_tool")
        )
    if fenced:
        delete_id = service.operation(
            identifier, "DELETE", {}, source_id=service.ledger.delete_fence_source(SCOPE)
        )
        assert service.ledger.is_delete_fenced(identifier, SCOPE, None)

    def unexpected_content(_value):
        raise AssertionError("Legacy credential reached an outbound provider")

    monkeypatch.setattr(service.store.embedder, "embed_documents", unexpected_content)
    monkeypatch.setattr(service.extractor, "extract", unexpected_content)
    assert service.recover() == 2
    assert service.store.count() == 0
    op = service.ledger.row("operations", op_id)
    failed_event = service.ledger.row("events", event_id)
    assert op["status"] == "PENDING"
    assert failed_event["status"] == "FAILED"
    assert CREDENTIAL_REJECTED in failed_event["last_error"]
    assert CANARY not in failed_event["last_error"]
    assert CANARY in op["payload_json"]
    if fenced:
        assert service.ledger.row("operations", delete_id)["status"] == "COMMITTED"


def test_legacy_qdrant_hit_is_never_sent_to_relation_service(service, monkeypatch):
    """Keep a legacy credential-bearing hit local even during a clean new turn."""
    from qdrant_memory.dedupe import decide

    identifier = point_id(SCOPE, "manual_tool", "legacy-record")
    service.store.upsert([(identifier, payload(SECRET, SCOPE, "manual_tool"))])
    assert service.store.search("Use dogs.", SCOPE)[0].id == identifier

    def unexpected_relation(*_args, **_kwargs):
        raise AssertionError("Legacy text reached relation review")

    monkeypatch.setattr(service.extractor, "relation", unexpected_relation)
    assert decide(
        "Use dogs.",
        SCOPE,
        service.store,
        service.extractor,
        {"similarity_review_threshold": 0.0},
    ) == ("ADD", None, {})
    assert service.store.get(identifier, SCOPE).payload["text"] == SECRET


@pytest.mark.parametrize(
    "clean_score, expected", [(0.9, ("SKIP", "clean", {})), (0.3, ("ADD", None, {}))]
)
def test_ordinary_dedupe_reviews_first_clean_hit(service, monkeypatch, clean_score, expected):
    """Skip legacy credentials and apply the review threshold to the clean hit."""
    from qdrant_memory.dedupe import decide

    legacy = SimpleNamespace(id="legacy", score=1.0, payload={"text": SECRET})
    clean = SimpleNamespace(id="clean", score=clean_score, payload={"text": "I use cats."})
    monkeypatch.setattr(service.store, "search", lambda *_args, **_kwargs: [legacy, clean])
    reviewed = []

    def relation(old_text, _text):
        reviewed.append(old_text)
        return "SAME"

    monkeypatch.setattr(service.extractor, "relation", relation)
    assert (
        decide(
            "Use cats.",
            SCOPE,
            service.store,
            service.extractor,
            {"similarity_review_threshold": 0.8},
        )
        == expected
    )
    assert reviewed == ([clean.payload["text"]] if clean_score >= 0.8 else [])


def test_legacy_receipt_does_not_prevent_unrelated_owner_recovery(service, monkeypatch):
    """Retain the contaminated plan, replay the clean one and keep new writes blocked."""
    token = "t" * 40
    owner = SharedOwner(service, [grant(token, "mac")])
    lifecycle = OwnerLifecycle(owner)
    authority = lifecycle._authority(token)
    event = {
        "event_id": "legacy",
        "session_id": "synthetic",
        "kind": "turn_completed",
        "user": SECRET,
        "assistant": "ack",
    }
    with monkeypatch.context() as legacy:
        legacy.setattr(service.ledger, "require_credential_free", lambda _: None)
        lifecycle._new_plan(service.ledger, "legacy", "legacy", authority, event)
    safe = {**event, "event_id": "safe", "user": "Prefer cats."}
    lifecycle._new_plan(service.ledger, "safe", "safe", authority, safe)
    lifecycle.recover()
    assert owner.blocked
    with pytest.raises(SharedRecoveryRequiredError):
        owner.call(token, "qdrant_memory_add", {"text": "Prefer dogs.", "request_id": "new"})
    assert service.store.count() == 1
    remaining = service.ledger.db.execute(
        "SELECT request_key FROM owner_events_v1 WHERE event_json!='{}'"
    ).fetchall()
    assert [row["request_key"] for row in remaining] == ["legacy"]
