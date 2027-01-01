"""Tests for stage-specific NC108 fault injection and v2 experiment manifests."""

from __future__ import annotations

import pytest

from scripts.natural_eval_stage_faults import (
    EXPERIMENT_FORMAT_V2,
    VALID_STAGES,
    FaultNotExercisedError,
    FaultSpec,
    StageFaultController,
    build_manifest_v2,
    classify_embedding_stage,
    manifest_sha256,
)


def test_current_turn_recall_cannot_consume_capture_embedding_fault():
    """Recall and prefetch embedding calls must never absorb a capture_embedding fault."""
    controller = StageFaultController([FaultSpec(stage="capture_embedding", mode="once")])

    recall_stage = classify_embedding_stage(in_current_turn_recall=True)
    prefetch_stage = classify_embedding_stage(in_background_prefetch=True)
    capture_stage = classify_embedding_stage(in_capture_worker=True)

    assert controller.check(recall_stage, turn=0) is None
    assert controller.check(prefetch_stage, turn=0) is None
    assert controller.check("qdrant_query", turn=0) is None
    assert controller.check("persistent_write", turn=0) is None

    with pytest.raises(FaultNotExercisedError, match="capture_embedding"):
        controller.assert_target_stages_exercised()

    hit = controller.check(capture_stage, turn=0)
    assert hit is not None
    assert hit.stage == "capture_embedding"
    assert hit.status == 503
    assert controller.check(capture_stage, turn=0) is None
    controller.assert_target_stages_exercised()

    summary = controller.summary()
    assert summary["injected_by_stage"] == {"capture_embedding": 1}
    assert summary["stage_counts"][recall_stage] == 1
    assert summary["stage_counts"][prefetch_stage] == 1
    assert summary["stage_counts"][capture_stage] == 2


def test_all_five_stages_are_isolated_and_nth_mode_targets_exact_call():
    """Each declared fault stage triggers only on its matching operation and occurrence."""
    assert VALID_STAGES == {
        "capture_embedding",
        "recall_embedding",
        "background_prefetch",
        "qdrant_query",
        "persistent_write",
    }
    controller = StageFaultController(
        [
            FaultSpec(stage="qdrant_query", mode="nth", occurrence=2, error_code="qdrant_timeout"),
            FaultSpec(stage="persistent_write", mode="once", error_code="disk_write_outage"),
        ]
    )
    assert controller.check("qdrant_query") is None
    second = controller.check("qdrant_query")
    assert second is not None
    assert second.error_code == "qdrant_timeout"
    assert controller.check("qdrant_query") is None
    assert controller.check("capture_embedding") is None
    assert controller.check("persistent_write") is not None
    controller.assert_target_stages_exercised()


def test_ambiguous_embedding_origin_is_rejected():
    """Reject missing or overlapping embedding origins so faults cannot be misrouted."""
    with pytest.raises(ValueError, match="exactly one"):
        classify_embedding_stage()
    with pytest.raises(ValueError, match="exactly one"):
        classify_embedding_stage(in_capture_worker=True, in_current_turn_recall=True)


def test_manifest_v2_uses_independent_format_and_deterministic_digest():
    """Keep v2 experiments separate from historical v1 manifests and hashes."""
    manifest = build_manifest_v2(
        run_id="nc108-stage-v2-sample",
        harness_commit="0cfe271",
        bound_files={"scripts/natural_eval_stage_faults.py": "abc123"},
        lanes=[{"id": "stable-D-current-turn-stage-v2", "arm": "D"}],
        gates={"first_turn_effective_recall": {"min": 0.85}},
        scoring_version="v2-proposed",
    )
    assert manifest["format"] == EXPERIMENT_FORMAT_V2
    assert manifest["scoring_version"] == "v2-proposed"
    assert manifest["fault_model"]["require_target_exercised"] is True
    assert set(manifest["fault_model"]["stages"]) == VALID_STAGES
    assert manifest_sha256(manifest) == manifest_sha256(dict(manifest))


def test_startup_probe_is_never_classified_as_capture_embedding():
    """qdrant_store.initialize dimension probes must not consume capture_embedding faults."""
    from scripts.natural_eval_stage_faults import classify_embed_stage

    assert (
        classify_embed_stage(
            [("qdrant_memory.qdrant_store", "initialize")],
            texts=["embedding dimension probe"],
        )
        == "startup_probe"
    )
    assert (
        classify_embed_stage(
            [("qdrant_memory.embedding", "embed_documents")],
            texts=["embedding dimension probe"],
        )
        == "startup_probe"
    )
    assert (
        classify_embed_stage(
            [("qdrant_memory.qdrant_store", "initialize")],
            texts=["some other text"],
        )
        == "startup_probe"
    )
    assert (
        classify_embed_stage(
            [("qdrant_memory.current_recall", "search")],
            texts=["What is my favorite color?"],
        )
        == "recall_embedding"
    )
    assert (
        classify_embed_stage(
            [("qdrant_memory.runtime", "_run_recall")],
            texts=["prefetch"],
        )
        == "background_prefetch"
    )
    assert (
        classify_embed_stage(
            [("qdrant_memory.runtime", "_run_event")],
            texts=["Atlas uses PostgreSQL."],
        )
        == "capture_embedding"
    )


def test_diagnostic_search_and_unknown_frames_cannot_consume_capture_fault():
    """Require a real capture frame even when an evaluation ends with a search."""
    controller = StageFaultController([FaultSpec(stage="capture_embedding")])
    search = ("qdrant_memory.qdrant_store", "search")
    diagnostic = ("scripts.natural_eval.worker", "diagnostic")
    for frames, expected in (
        ([diagnostic, ("qdrant_memory.qdrant_store", "initialize")], "startup_probe"),
        ([search, diagnostic], "diagnostic"),
        ([("wrapper", "add"), search, diagnostic], "diagnostic"),
        ([search], "unclassified"),
        ([], "unclassified"),
    ):
        stage, fault = controller.check_embedding(iter(frames))
        assert fault is None
        assert stage == expected
        assert stage not in VALID_STAGES
    with pytest.raises(FaultNotExercisedError):
        controller.assert_target_stages_exercised()
    _, hit = controller.check_embedding([("qdrant_memory.runtime", "_run_event")])
    assert hit is not None
    controller.assert_target_stages_exercised()


@pytest.mark.parametrize("capture", [False, True])
def test_worker_diagnostic_does_not_consume_embedding_outage(tmp_path, monkeypatch, capture):
    """Exercise a diagnostic query and a capture through the same HTTP embedder."""
    import threading
    from types import SimpleNamespace

    import httpx

    from qdrant_memory.embedding import HTTPEmbeddingProvider
    from qdrant_memory.models import Scope
    from scripts.natural_eval.worker import Driver, initial_trace

    service = SimpleNamespace(calls=[], phase="capture", set_fault=lambda value: None)
    driver = Driver(
        dict(
            case={},
            lane={},
            config={"stage_embedding_faults": True},
            work=tmp_path,
            profile="main",
            trace=initial_trace(),
        ),
        service,
    )
    monkeypatch.setattr(
        HTTPEmbeddingProvider, "_embed", driver.wrap_embedding(HTTPEmbeddingProvider._embed)
    )
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"embeddings": [[1.0]]}))
    with httpx.Client(transport=transport) as client:
        provider = HTTPEmbeddingProvider(
            dict(provider="ollama", base_url="http://127.0.0.1", dimensions=1, model="test"),
            client=client,
            secret_reader=lambda name: None,
        )

        def search(question, scope, top_k):
            assert provider.embed_query(question) == [1.0]
            return []

        def _run_event():
            driver.diagnostic()
            if capture:
                with pytest.raises(httpx.HTTPStatusError) as error:
                    provider.embed_query("candidate")
                assert error.value.response.status_code == 503
                assert provider.embed_query("retry") == [1.0]

        def conversation(text, **kwargs):
            _run_event()
            service.calls.append({"kind": "chat", "turn": 1})
            return {"final_response": "ok"}

        driver.agent = SimpleNamespace(run_conversation=conversation)
        driver.ensure = lambda user: None
        driver.drain = lambda: None
        driver.provider = SimpleNamespace(
            default_scope=Scope("alice", None),
            runtime=SimpleNamespace(lock=threading.Lock(), store=SimpleNamespace(search=search)),
        )
        driver.trace["questions"].append(
            dict(question="probe", profile="main", session=None, user="alice")
        )
        step = {"text": "fact", "fault": "embed_once"}
        if capture:
            driver.converse(1, step, "capture")
        else:
            with pytest.raises(FaultNotExercisedError, match="capture_embedding"):
                driver.converse(1, step, "capture")
        assert driver.embedding_faults is None
        events = [
            (e["stage"], e["fault_injected"])
            for e in driver.trace["events"]
            if e["kind"] == "embedding_stage"
        ]
        expected = [("diagnostic", False)]
        if capture:
            expected.extend([("capture_embedding", True), ("capture_embedding", False)])
        assert events == expected
