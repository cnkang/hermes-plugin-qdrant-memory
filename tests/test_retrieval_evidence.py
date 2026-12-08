"""Reject invalid datasets and ranking observations before they can certify quality."""

import json
from types import SimpleNamespace

import pytest

from qdrant_memory.models import Scope
from scripts import evaluate
from scripts import evaluate_query_variants as variants
from scripts import evaluate_shared as shared


@pytest.mark.parametrize(
    "corpus,queries",
    [
        ([], {}),
        ({"memories": [None]}, {}),
        ({"memories": [{"id": " ", "text": "fact"}]}, {}),
        ({"memories": [{"id": "a", "text": " "}]}, {}),
        ({"memories": [{"id": "a", "text": "fact"}] * 2}, {}),
        (None, {}),
        (None, {"queries": []}),
        (None, {"queries": [None]}),
        (None, {"queries": [{"broad": "x", "focused": "y", "relevant_ids": ["a"]}]}),
        (None, {"queries": [{"id": " ", "broad": "x", "focused": "y", "relevant_ids": ["a"]}]}),
        (None, {"queries": [{"id": "q", "broad": "x", "focused": "y", "relevant_ids": ["a"]}] * 2}),
        (None, {"queries": [{"id": "q", "broad": " ", "focused": "y", "relevant_ids": ["a"]}]}),
        (None, {"queries": [{"id": "q", "broad": "x", "relevant_ids": ["a"]}]}),
        (None, {"queries": [{"id": "q", "broad": "x", "focused": "y", "relevant_ids": []}]}),
        (
            None,
            {"queries": [{"id": "q", "broad": "x", "focused": "y", "relevant_ids": ["a", "a"]}]},
        ),
        (None, {"queries": [{"id": "q", "broad": "x", "focused": "y", "relevant_ids": ["other"]}]}),
    ],
)
def test_invalid_variants_do_not_start_services(tmp_path, monkeypatch, corpus, queries):
    """Reject malformed variants before any service can start."""
    corpus = {"memories": [{"id": "a", "text": "fact"}]} if corpus is None else corpus
    corpus_file, query_file = tmp_path / "corpus", tmp_path / "queries"
    corpus_file.write_text(json.dumps(corpus))
    query_file.write_text(json.dumps(queries))
    monkeypatch.setattr(variants, "load_config", lambda *a: pytest.fail("started evaluation"))
    with pytest.raises(ValueError):
        variants.main(["--corpus", str(corpus_file), "--variants", str(query_file)])


def test_invalid_ordinary_and_shared_datasets_stop_before_services(tmp_path, monkeypatch):
    """Stop ordinary and shared evaluators at their input boundary."""
    dataset = {
        "memories": [{"id": "a", "text": "fact"}],
        "queries": [{"query": "fact", "relevant_ids": ["a", "a"]}],
    }
    path = tmp_path / "dataset"
    path.write_text(json.dumps(dataset))
    with monkeypatch.context() as patch:
        patch.setattr(evaluate, "load_config", lambda *a: pytest.fail("started evaluation"))
        patch.setattr(shared.uuid, "uuid4", lambda: pytest.fail("started shared evaluation"))
        with pytest.raises(ValueError, match="duplicate"):
            evaluate.main(["--dataset", str(path)])
        with pytest.raises(ValueError, match="duplicate"):
            shared.run(SimpleNamespace(dataset=path))
    with pytest.raises(ValueError, match="duplicate"):
        evaluate.evaluate(dataset, object(), Scope("audit", "test"))
    with pytest.raises(ValueError, match="duplicate"):
        shared.measure(dataset, lambda *a: pytest.fail("called tools"), True)


class RankedStore:
    """Return a predictable prefix of the inserted corpus."""

    def upsert(self, rows):
        """Retain the synthetic corpus for the next search."""
        self.rows = rows

    def search(self, query, scope, *, top_k):
        """Return synthetic results up to the requested depth."""
        return [SimpleNamespace(id=identifier, score=0.75) for identifier, _ in self.rows[:top_k]]


def test_all_abstention_is_observed_but_relevance_is_unmeasured():
    """Report latency and top scores with no fabricated relevance metrics."""
    output = evaluate.evaluate(
        {
            "memories": [{"id": "a", "text": "fact"}],
            "queries": [{"query": "unknown", "relevant_ids": []}],
            "allow_abstention": True,
        },
        RankedStore(),
        Scope("audit", "test"),
    )
    assert output["labeled_queries"] == 0
    assert output["abstention_queries"] == output["samples"] == 1
    assert output["abstention_top1_score"]["p50"] == 0.75
    assert output["by_category"] == {}
    assert not output["relevance_quality_measured"]
    for key in ("recall_at_5", "hit_rate_at_5", "precision_at_5", "mrr"):
        assert output[key] is None


def test_distinct_metric_examples():
    """Distinguish recall, hit rate, reciprocal rank and precision."""
    ids = [str(i) for i in range(6)]
    dataset = {
        "memories": [{"id": i, "text": f"fact {i}"} for i in ids],
        "queries": [{"query": "q", "relevant_ids": ids[::2] + [ids[-1]]}],
    }
    result = evaluate.evaluate(dataset, RankedStore(), Scope("audit", "test"))
    assert result["recall_at_1"] == 0.25
    assert result["hit_rate_at_1"] == 1
    result = variants.metrics(ids, {ids[-1]})
    assert result["mrr_at_5"] == 0
    assert result["mrr_at_10"] == result["mrr"] == 1 / 6
    assert result["recall_at_3"] == 0
    assert result["recall_at_8"] == 1
    assert result["precision_at_8"] == 1 / 8
    assert result["ndcg_at_10"] > result["ndcg_at_5"]
    dataset["memories"] = dataset["memories"][:1]
    dataset["queries"][0]["relevant_ids"] = ["0"]
    result = evaluate.evaluate(dataset, RankedStore(), Scope("audit", "test"))
    assert result["precision_at_5"] == 1
    assert shared.quality([{"id": "0"}], {"0"})["precision_at_5"] == 0.2


def test_production_top8_and_diagnostic_top10_are_independent_requests():
    """Score actual top-8 and diagnostic top-10 rankings separately."""
    dataset = {
        "memories": [{"id": f"m{i}", "text": f"fact {i}"} for i in range(12)],
        "queries": [{"query": "q", "relevant_ids": ["m8", "m9"]}],
    }

    class DepthStore:
        def upsert(self, records):
            self.rows = records

        def search(self, query, scope, *, top_k):
            self.depths = getattr(self, "depths", []) + [top_k]
            order = [8, 0, 1, 2, 3, 4, 5, 6, 7, 9]
            if top_k == 10:
                order = [0, 8, 1, 2, 3, 4, 5, 6, 7, 9]
            return [SimpleNamespace(id=self.rows[index][0], score=0.5) for index in order[:top_k]]

    store = DepthStore()
    output = evaluate.evaluate(dataset, store, Scope("audit", "test"), candidate_depth=24)

    assert store.depths == [8, 10]
    assert output["search_depth"] == {
        "production_default": 8,
        "requested_production_depth": 8,
        "diagnostic_depth": 10,
        "candidate_depth": 24,
        "legacy_mrr_semantics": "MRR@10",
    }
    assert output["metric_schema_version"] == 2
    assert output["production_metrics"]["recall_at_8"] == 0.5
    assert output["diagnostic_metrics"]["recall_at_10"] == 1
    assert output["mrr"] == output["mrr_at_10"] == 0.5
    assert output["depth_comparison"]["different_top_8_count"] == 1
    case = output["depth_comparison"]["cases"][0]
    assert case["production_top_8"] != case["diagnostic_top_10_prefix_8"]
    assert output["search_latency_ms_p50"] is not None
    assert output["diagnostic_search_latency_ms_p50"] is not None


@pytest.mark.parametrize("duplicate", ["gold", "irrelevant"])
def test_duplicate_ranked_ids_are_invalid(duplicate):
    """Reject duplicates whether or not they are relevant."""
    with pytest.raises(ValueError, match="duplicate"):
        shared.quality([{"id": duplicate}] * 2, {"gold"})


@pytest.mark.parametrize("cutoff", [0, -1, 10, 5.0, "5", True])
def test_shared_cutoff_matches_legacy_field_names(cutoff):
    """Reject cutoffs that would mislabel the returned metrics."""
    with pytest.raises(ValueError, match="k=5"):
        shared.quality([], {"gold"}, cutoff)


@pytest.mark.parametrize("ids", [[], ["other"], ["a", "b"], ["other", "b", "a"]])
def test_shared_scores_are_bounded(ids):
    """Score empty, fully relevant and partly relevant rankings."""
    scores = shared.quality([{"id": identifier} for identifier in ids], {"a", "b"})
    assert all(0 <= value <= 1 for value in scores.values())
    assert scores["recall_at_5"] == len(set(ids) & {"a", "b"}) / 2
    assert scores["ndcg_at_5"] == 1 if ids == ["a", "b"] else scores["ndcg_at_5"] < 1
    assert scores["recall_at_1"] == int(bool(ids and ids[0] in {"a", "b"})) / 2
    assert scores["precision_at_3"] == len(set(ids[:3]) & {"a", "b"}) / 3
    assert scores["mrr"] == shared.reciprocal_rank(ids, {"a", "b"})


@pytest.mark.parametrize("row", [None, {}, {"id": " "}, {"id": 5}])
def test_shared_invalid_ranked_identity(row):
    """Reject invalid ranked identities and missing gold labels."""
    with pytest.raises(ValueError):
        shared.quality([row], {"gold"})
    with pytest.raises(ValueError):
        shared.quality([], set())


@pytest.mark.parametrize(
    "rows,expected,error",
    [
        ([{"id": "saved-other"}, {"id": "saved-gold"}], 0.5, None),
        ([], 0, None),
        ([{"id": "foreign"}], None, "outside the evaluation corpus"),
        ([{"id": "saved-gold"}] * 2, None, "duplicate"),
        ([{"id": "saved-other"}] * 2, None, "duplicate"),
        ([{}], None, "nonblank string IDs"),
    ],
)
def test_shared_measure_requires_saved_corpus_ids(rows, expected, error):
    """Check measured identities against saved records without changing relevance scoring."""
    dataset = {
        "memories": [{"id": key, "text": f"saved-{key}"} for key in ("gold", "other")],
        "queries": [{"query": "q", "relevant_ids": ["gold"]}],
    }

    def invoke(name, args):
        if name == "qdrant_memory_add":
            return {"id": args["text"]}
        assert name == "qdrant_memory_search"
        return {"memories": rows}

    if error:
        with pytest.raises(ValueError, match=error):
            shared.measure(dataset, invoke, True)
    else:
        result = shared.measure(dataset, invoke, True)["quality"]
        assert result == shared.quality(rows, {"saved-gold"})
        assert result["mrr"] == expected
