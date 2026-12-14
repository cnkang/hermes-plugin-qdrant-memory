"""Reject invalid datasets and ranking observations before they can certify quality."""

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from qdrant_memory import config
from qdrant_memory.config import DEFAULTS
from qdrant_memory.models import Scope
from scripts import evaluate
from scripts import evaluate_query_variants as variants
from scripts import evaluate_shared as shared

EVALUATION_URL = "http://127.0.0.1:19184"


@pytest.mark.parametrize(
    "endpoint",
    (
        "https://memory.example:443",
        "http://user@127.0.0.1:19184",
        f"{EVALUATION_URL}/path",
        f"{EVALUATION_URL}/?",
        f"{EVALUATION_URL}/#",
        "http://127.0.0.1:bad",
    ),
)
def test_embedding_override_rejects_nonlocal_or_nonorigin_values(endpoint):
    """Keep explicit isolated evaluation on an anonymous loopback origin."""
    with pytest.raises(evaluate.argparse.ArgumentTypeError, match="anonymous loopback"):
        evaluate.anonymous_loopback_url(endpoint)


def test_isolated_embedding_does_not_resolve_active_profile_secrets(tmp_path, monkeypatch):
    """Build the explicit pipeline without loading secret scope or ambient proxies."""
    from qdrant_memory import embedding as embedding_module

    def unexpected_secret(_name):
        raise AssertionError("The experiment accessed the active secret scope")

    # Patch the provider's imported binding; config.secret alone would miss it.
    monkeypatch.setattr(config, "secret", unexpected_secret)
    monkeypatch.setattr(embedding_module, "secret", unexpected_secret)
    assert evaluate.anonymous_loopback_url("http://[::1]:19184/") == "http://[::1]:19184"
    cfg, embedder = evaluate.evaluation_embedding(tmp_path, EVALUATION_URL)
    try:
        assert cfg["qdrant"]["mode"] == "embedded"
        assert embedder.cfg["model"] == "qwen3-embedding:4b"
        assert "Authorization" not in embedder.client.headers
        assert not embedder.client.trust_env
        assert not embedder.client.follow_redirects
        # The isolated pipeline must keep its null secret reader even if the
        # module-level default binding later becomes active.
        assert embedder.client.headers.get("Authorization") is None
    finally:
        embedder.close()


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
    monkeypatch.setattr(
        variants, "evaluation_embedding", lambda *a: pytest.fail("started evaluation")
    )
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
    assert output["multi_relevant_production"] == {
        "queries": 0,
        "hit_queries": 0,
        "complete_queries": 0,
        "mean_recall_at_8": None,
        "cases": [],
    }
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


def test_production_top8_and_diagnostic_top10_are_independent_requests(monkeypatch):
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

    def timed_search_at_depths(store, scope, query, *, production_first, set_phase=None):
        order = (("production", 8, 11.0), ("diagnostic", 10, 37.0))
        results = {}
        for name, depth, latency_ms in order if production_first else reversed(order):
            if set_phase is not None:
                set_phase(name)
            hits = store.search(query, scope, top_k=depth)
            results[name] = hits, latency_ms
        return results["production"], results["diagnostic"]

    monkeypatch.setattr(evaluate, "search_at_depths", timed_search_at_depths)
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
    assert output["search_latency_ms_p50"] == 11.0
    assert output["diagnostic_search_latency_ms_p50"] == 37.0
    # Copying production latency into the diagnostic field must not satisfy this test.
    assert output["search_latency_ms_p50"] != output["diagnostic_search_latency_ms_p50"]


def test_request_order_is_balanced_without_swapping_metric_sources():
    """Alternate depth order while keeping production and diagnostic results separate."""
    dataset = {
        "memories": [{"id": "gold", "text": "fact"}],
        "queries": [{"query": query, "relevant_ids": ["gold"]} for query in ("odd", "even")],
    }
    calls = []
    store = RankedStore()
    search = store.search

    def ordered_search(query, scope, *, top_k):
        calls.append((query, top_k))
        return search(query, scope, top_k=top_k) if top_k == 8 else []

    store.search = ordered_search
    report = evaluate.evaluate(dataset, store, Scope("audit", "test"))
    assert calls == [("odd", 8), ("odd", 10), ("even", 10), ("even", 8)]
    assert report["mrr_at_8"] == 1
    assert report["mrr"] == report["mrr_at_10"] == 0


def test_shared_production_and_diagnostic_are_distinct_transport_configurations(
    tmp_path, monkeypatch
):
    """Drive the harness through both transports and verify the saved profile settings."""
    dataset = {
        "memories": [{"id": str(i), "text": f"fact {i}"} for i in range(26)],
        "queries": [{"query": "target", "relevant_ids": ["25"]}],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(dataset))
    args = SimpleNamespace(
        dataset=path,
        model="fixture",
        dimensions=2,
        qdrant_url=None,
        embedding_url="fixture",
        repeats=1,
    )
    calls = []
    initialized = []
    profiles = {}
    runtime = SimpleNamespace(
        store=SimpleNamespace(embedder=SimpleNamespace(fingerprint="fixture"))
    )

    def initialize(command, **_):
        home = Path(command[4])
        profiles[home.name] = json.loads((home / "qdrant-memory.json").read_text())["search"]
        initialized.append(home.name)
        return SimpleNamespace(returncode=0)

    def tool(lane, name, values):
        if name == "qdrant_memory_add":
            return {"id": values["text"]}
        assert name == "qdrant_memory_search"
        if values["query"] == "Recovery performance probe":
            return {"memories": [{"text": "Recovery performance probe"}]}
        assert values["query"] == "target"
        cfg = profiles[lane]
        calls.append((lane, cfg["top_k"], cfg["candidate_k"]))
        ids = [25, *range(7)] if cfg["top_k"] == 8 else [*range(9), 25]
        return {"memories": [{"id": f"fact {i}", "user_id": "evaluation"} for i in ids]}

    @contextmanager
    def open_fixture_runtime(home, **_):
        runtime.lane = home.name
        yield runtime

    @contextmanager
    def service(home, _):
        yield home.name, 10, 20

    def interrupt(*_):
        raise InterruptedError

    monkeypatch.setattr(
        shared, "subprocess", SimpleNamespace(run=initialize, DEVNULL=shared.subprocess.DEVNULL)
    )
    monkeypatch.setattr(shared, "open_runtime", open_fixture_runtime)
    monkeypatch.setattr(
        shared, "call_tool", lambda runtime, name, values: tool(runtime.lane, name, values)
    )
    monkeypatch.setattr(shared, "service", service)
    monkeypatch.setattr(shared, "call", lambda lane, _, name, values: tool(lane, name, values))
    monkeypatch.setattr(shared, "load_policy", lambda _: None)
    monkeypatch.setattr(shared, "SharedOwner", lambda *_: SimpleNamespace(call=interrupt))
    report = shared.run(args)

    assert initialized == [
        "production-private",
        "production-shared",
        "diagnostic-shared",
        "diagnostic-private",
    ]
    assert set(calls) == {
        ("production-private", DEFAULTS["search"]["top_k"], DEFAULTS["search"]["candidate_k"]),
        ("production-shared", DEFAULTS["search"]["top_k"], DEFAULTS["search"]["candidate_k"]),
        ("diagnostic-private", 10, 26),
        ("diagnostic-shared", 10, 26),
    }
    assert report["modes"] == report["profiles"]["diagnostic"]["modes"]
    assert report["ranking_comparisons"]["private"]["different_top_8_count"] == 1
    assert report["ranking_comparisons"]["shared"]["different_top_8_count"] == 1
    for mode in ("private", "shared"):
        production = report["profiles"]["production"]["modes"][mode]["quality"]
        diagnostic = report["modes"][mode]["quality"]
        assert production["mrr_at_8"] == 1
        assert production["precision_at_5"] == 0.2
        assert "mrr_at_10" not in production
        assert "mrr" not in production
        assert diagnostic["mrr_at_8"] == 0
        assert diagnostic["mrr"] == diagnostic["mrr_at_10"] == 0.1
        case = report["ranking_comparisons"][mode]["cases"][0]
        assert case["production_top_8"] != case["diagnostic_top_8"]
        assert not case["same_top_8"]

    args.profile = "production"
    initialized.clear()
    production_only = shared.run(args)
    assert initialized == ["production-private", "production-shared"]
    assert list(production_only["profiles"]) == ["production"]
    assert "modes" not in production_only
    assert 10 not in production_only["metric_cutoffs"]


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
    # Expected MRR is calculated independently of reciprocal_rank().
    expected_mrr = 0.0
    for rank, identifier in enumerate(ids, 1):
        if identifier in {"a", "b"}:
            expected_mrr = 1 / rank
            break
    assert scores["mrr"] == expected_mrr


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


def test_publish_json_refuses_concurrent_or_existing_reports(tmp_path):
    """Refuse to clobber a completed report or a second concurrent publisher."""
    path = tmp_path / "nested" / "report.json"
    evaluate.publish_json(path, '{"ok": true}')
    assert path.read_text(encoding="utf-8") == '{"ok": true}\n'
    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        evaluate.publish_json(path, '{"other": true}')
    racing = tmp_path / "nested" / "race.json"
    lock = racing.with_name(racing.name + ".publishing")
    lock.write_text("held", encoding="utf-8")
    with pytest.raises(FileExistsError, match="already publishing"):
        evaluate.publish_json(racing, '{"race": true}')
    lock.unlink()
    evaluate.publish_json(racing, '{"fresh": true}')
    assert racing.read_text(encoding="utf-8") == '{"fresh": true}\n'


def test_query_variant_summary_keeps_output_directory_components():
    """CLI summaries must keep directory components of --output."""
    import inspect

    source = inspect.getsource(variants.main)
    assert "str(args.output)" in source
    assert "args.output.name" not in source


def test_multi_fact_coverage_distinguishes_hit_from_complete():
    """Keep partial retrieval and no-answer observations out of the all-facts count."""
    ids = [f"m{i}" for i in range(12)]
    result = evaluate.evaluate(
        {
            "memories": [{"id": i, "text": f"fact {i}"} for i in ids],
            "queries": [
                {"query": "complete", "relevant_ids": ["m0", "m1"]},
                {"query": "partial", "relevant_ids": ["m2", "m8"]},
                {"query": "miss", "relevant_ids": ["m9", "m10"]},
                {"query": "single", "relevant_ids": ["m3"]},
                {"query": "unknown", "relevant_ids": []},
            ],
            "allow_abstention": True,
        },
        RankedStore(),
        Scope("audit", "test"),
    )
    assert result["multi_relevant_production"] == {
        "queries": 3,
        "hit_queries": 2,
        "complete_queries": 1,
        "mean_recall_at_8": 0.5,
        "cases": [
            {"query_index": 1, "expected": 2, "matched": 2, "missing_ids": []},
            {"query_index": 2, "expected": 2, "matched": 1, "missing_ids": ["m8"]},
            {"query_index": 3, "expected": 2, "matched": 0, "missing_ids": ["m10", "m9"]},
        ],
    }
