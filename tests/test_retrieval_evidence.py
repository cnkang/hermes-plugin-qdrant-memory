"""Reject invalid datasets and ranking observations before they can certify quality."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from qdrant_memory.config import DEFAULTS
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
        self.top_k = top_k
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
    assert output["production_top_k"] == 8
    assert output["metric_cutoffs"] == [1, 3, 5, 8, 10]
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
    assert result["mrr_at_8"] == result["mrr"] == 1 / 6
    assert result["mrr_at_10"] == 1 / 6
    dataset["memories"] = dataset["memories"][:1]
    dataset["queries"][0]["relevant_ids"] = ["0"]
    result = evaluate.evaluate(dataset, RankedStore(), Scope("audit", "test"))
    assert result["precision_at_5"] == result["precision_at_8"] == 1
    assert shared.quality([{"id": "0"}], {"0"})["precision_at_5"] == 0.2


def test_production_comparison_cutoff_is_eight():
    """Legacy mrr follows K=8. K=10 is scored only from a deeper ranking."""
    ids = [str(i) for i in range(10)]
    dataset = {
        "memories": [{"id": identifier, "text": f"fact {identifier}"} for identifier in ids],
        "queries": [{"query": "q", "relevant_ids": [ids[8]]}],
    }
    store = RankedStore()
    result = evaluate.evaluate(dataset, store, Scope("audit", "test"))
    assert store.top_k == max(evaluate.METRIC_CUTOFFS) == 10
    assert result["production_top_k"] == evaluate.PRODUCTION_TOP_K == 8
    assert result["mrr_at_8"] == result["mrr"] == result["hit_rate_at_8"] == 0
    assert result["recall_at_8"] == 0
    assert result["hit_rate_at_10"] == result["recall_at_10"] == 1
    assert result["mrr_at_10"] == pytest.approx(1 / 9)
    assert result["precision_at_8"] == 0
    assert result["precision_at_10"] == pytest.approx(0.1)
    ranked = variants.metrics(ids, {ids[8]}, corpus_size=len(ids))
    assert ranked["mrr"] == ranked["mrr_at_8"] == 0
    assert ranked["mrr_at_10"] == pytest.approx(1 / 9)
    assert ranked["precision_at_10"] == pytest.approx(0.1)


def test_eval_profiles_use_production_top_k():
    """Disposable profiles compare at production top_k, not the old cutoff of 10."""
    assert evaluate.PRODUCTION_TOP_K == DEFAULTS["search"]["top_k"] == 8
    assert evaluate.PRODUCTION_CANDIDATE_K == DEFAULTS["search"]["candidate_k"] == 24
    assert evaluate.disposable_search_settings() == {
        "top_k": DEFAULTS["search"]["top_k"],
        "candidate_k": DEFAULTS["search"]["candidate_k"],
    }
    assert variants.disposable_search_settings() == evaluate.disposable_search_settings()
    assert shared.search_settings(12) == evaluate.disposable_search_settings()
    assert shared.search_settings(40) == {
        "top_k": DEFAULTS["search"]["top_k"],
        "candidate_k": 40,
    }


def test_evaluator_mains_pass_production_search_settings(tmp_path, monkeypatch):
    """Stop each entry point at configuration and require the production search depth."""
    dataset = {
        "memories": [{"id": "a", "text": "fact"}],
        "queries": [{"query": "fact", "relevant_ids": ["a"]}],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")
    seen = {}

    def stop_ordinary(_home, overrides):
        """Record ordinary search settings and refuse to open a store."""
        seen["ordinary"] = overrides["search"]
        raise RuntimeError("stop before services")

    monkeypatch.setattr(evaluate, "load_config", stop_ordinary)
    with pytest.raises(RuntimeError, match="stop before services"):
        evaluate.main(["--dataset", str(path)])

    corpus, queries = tmp_path / "corpus.json", tmp_path / "queries.json"
    corpus.write_text(json.dumps(dataset), encoding="utf-8")
    queries.write_text(
        json.dumps(
            {
                "queries": [
                    {"id": "q", "broad": "what", "focused": "which fact", "relevant_ids": ["a"]}
                ]
            }
        ),
        encoding="utf-8",
    )

    def stop_variants(_home, overrides):
        """Record query-variant search settings and refuse to open a store."""
        seen["variants"] = overrides["search"]
        raise RuntimeError("stop before services")

    monkeypatch.setattr(variants, "load_config", stop_variants)
    with pytest.raises(RuntimeError, match="stop before services"):
        variants.main(["--corpus", str(corpus), "--variants", str(queries)])

    original_run = shared.subprocess.run

    def stop_shared(command, *args, **kwargs):
        """Read the shared profile after it is written and refuse to start it."""
        if isinstance(command, (list, tuple)) and "qdrant_memory.standalone" in command:
            home = Path(command[command.index("--home") + 1])
            seen["shared"] = json.loads((home / "qdrant-memory.json").read_text(encoding="utf-8"))[
                "search"
            ]
            raise RuntimeError("stop before services")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(shared.subprocess, "run", stop_shared)
    with pytest.raises(RuntimeError, match="stop before services"):
        shared.run(
            SimpleNamespace(
                dataset=path,
                model="unused",
                dimensions=8,
                embedding_url="http://127.0.0.1:9",
                qdrant_url=None,
                repeats=1,
            )
        )

    expected = evaluate.disposable_search_settings()
    assert seen == {"ordinary": expected, "variants": expected, "shared": expected}
    assert expected["top_k"] == DEFAULTS["search"]["top_k"] == 8


def test_historical_pilot_is_not_a_production_k8_baseline():
    """Keep the October 6 12/12 recording historical. Do not relabel it as K=8."""
    recorded = json.loads(
        (Path(__file__).resolve().parents[1] / "docs" / "retrieval-baseline.json").read_text(
            encoding="utf-8"
        )
    )
    assert recorded["date"] == "2026-10-06"
    assert recorded["memories"] == recorded["queries"] == 12
    assert recorded["recall_at_10"] == 1.0
    assert "production_top_k" not in recorded
    assert any("not a production recall guarantee" in note for note in recorded["notes"])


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
