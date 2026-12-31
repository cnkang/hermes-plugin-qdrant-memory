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
    from scripts.natural_eval_stage_faults import classify_embed_stage

    controller = StageFaultController([FaultSpec(stage="capture_embedding")])
    search = ("qdrant_memory.qdrant_store", "search")
    diagnostic = ("scripts.natural_eval.worker", "diagnostic")
    for frames, expected in (
        ([search, diagnostic], "diagnostic"),
        ([("wrapper", "add"), search, diagnostic], "diagnostic"),
        ([search], "unclassified"),
        ([], "unclassified"),
    ):
        stage = classify_embed_stage(iter(frames))
        assert stage == expected
        assert stage not in VALID_STAGES
    with pytest.raises(FaultNotExercisedError):
        controller.assert_target_stages_exercised()
    capture = classify_embed_stage([("qdrant_memory.runtime", "_run_event")])
    assert controller.check(capture) is not None
    controller.assert_target_stages_exercised()
