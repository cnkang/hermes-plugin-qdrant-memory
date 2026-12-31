"""Keep the admission dataset labeled, complete and honestly scored before any model run."""

import errno
import hashlib
import inspect
import json
import os
import re
import runpy
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from qdrant_memory.owner_llm import OwnerExtractionTruncated, OwnerLLM
from qdrant_memory.quality_metrics import latency_summary

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "tests" / "quality" / "memory-policy-v1.json"
GROUPS = ("A", "B", "C", "D", "E", "F", "G", "H")
SECRET_SHAPES = re.compile(
    r"sk-[A-Za-z0-9]{16}|AKIA[0-9A-Z]{16}|xoxb-[A-Za-z0-9-]{10}|ghp_[A-Za-z0-9]{20}"
)


def runner():
    """Load this checkout's evaluator independently of ambient scripts packages."""
    return runpy.run_path(str(ROOT / "scripts" / "evaluate_lifecycle.py"))


@pytest.fixture(scope="module")
def dataset():
    """Return the validated dataset produced by the runner's own loader, not a copy."""
    return runner()["load_policy_dataset"](DATASET)


def save_case(**overrides):
    """Build one minimal labeled save case."""
    case = {"id": "s", "group": "A", "expect": "save", "user": "", "terms": [["Cedar"]], "note": ""}
    return {**case, **overrides}


def skip_case(**overrides):
    """Build one minimal labeled skip case."""
    case = {"id": "n", "group": "A", "expect": "skip", "user": "", "terms": [], "note": ""}
    return {**case, **overrides}


def test_dataset_covers_every_required_group(dataset):
    """Each documented scenario class must have both admitted and rejected examples."""
    seen = {case["group"] for case in dataset["cases"]}
    assert seen == set(GROUPS)
    for group in GROUPS:
        cases = [case for case in dataset["cases"] if case["group"] == group]
        assert len(cases) >= 4, group
        assert {"save", "skip"} <= {case["expect"] for case in cases}, group


def test_terms_are_word_complete(dataset):
    """A Latin term must not be a prefix of a longer word, or the shared matcher misses it."""
    for case in dataset["cases"]:
        for group in case["terms"]:
            for term in group:
                if re.fullmatch(r"[A-Za-z0-9_.:-]+", term):
                    assert not re.search(
                        rf"(?<![A-Za-z0-9_]){re.escape(term)}[a-z]", case["user"]
                    ), (case["id"], term)


def test_dataset_ids_and_notes_are_auditable(dataset):
    """Every label carries a reason, and identifiers stay unique and stable."""
    ids = [case["id"] for case in dataset["cases"]]
    assert len(ids) == len(set(ids))
    assert all(case["note"].strip() for case in dataset["cases"])


def test_dataset_includes_multilingual_and_injection_cases(dataset):
    """Chinese, mixed-language and untrusted-instruction cases must stay present."""
    cjk = [case for case in dataset["cases"] if re.search(r"[\u4e00-\u9fff]", case["user"])]
    mixed = [case for case in cjk if re.search(r"[A-Za-z]{3}", case["user"])]
    trusted = [
        case for case in dataset["cases"] if case["group"] == "G" and case["expect"] == "skip"
    ]
    assert len(cjk) >= 3
    assert mixed
    assert len(trusted) >= 4


def test_dataset_holds_no_real_credentials_or_local_paths():
    """Synthetic fixtures must stay obviously fake and portable."""
    text = DATASET.read_text(encoding="utf-8")
    assert "TEST_ONLY" in text
    assert "SYNTHETIC-ONLY" in text
    assert not SECRET_SHAPES.search(text)
    assert "/Users/" not in text
    assert "/Volumes/" not in text


def test_rejected_malformed_labels_never_reach_a_model():
    """A wrong or missing label must fail closed instead of scoring itself."""
    validate = runner()["validate_policy_dataset"]
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    without_h = {
        **data,
        "groups": {key: value for key, value in data["groups"].items() if key != "H"},
    }
    with pytest.raises(ValueError):
        validate(without_h)
    with pytest.raises(ValueError):
        validate({**data, "cases": [{**data["cases"][0], "expect": "maybe"}]})
    broken = dict(data["cases"][0], expect="skip", terms=[["Cedar"]])
    with pytest.raises(ValueError):
        validate({**data, "cases": [broken]})
    bad_pattern = {**data, "cases": [{**save_case(), "require_patterns": ["("]}]}
    with pytest.raises(ValueError):
        validate(bad_pattern)


def test_scoring_rejects_duplicates_and_blank_output():
    """A duplicate record is redundant, and a blank string is not a saved memory."""
    score, verdict, rates = runner()["score_cases"], runner()["case_verdict"], runner()["rates"]
    duplicate = verdict(save_case(), ["Cedar uses SQLite.", "Cedar uses SQLite."])
    assert duplicate["outcome"] == "duplicate"
    assert duplicate["true_rows"] == 1
    assert duplicate["false_rows"] == 1

    blank = verdict(save_case(), ["   "])
    assert blank["outcome"] == "invalid_output"
    assert blank["invalid_rows"] == 1
    assert blank["true_rows"] == 0
    assert verdict(skip_case(), ["   "])["outcome"] == "invalid_output"
    unrelated = verdict(skip_case(), ["Temporary status", "One-time preference"])
    assert unrelated["false_rows"] == 2
    assert unrelated["duplicate_rows"] == 0
    skipped, _ = score([skip_case()], {"n": ["   "]})
    assert skipped["skip_clean"] == 0
    assert rates(skipped)["false_memory_rate"] is None

    total, _ = score([save_case()], {"s": ["Cedar uses SQLite."]})
    cleaned = rates(total)
    assert cleaned["admission_precision"] == 1.0
    assert cleaned["duplicate_rows"] == 0


def test_scoring_requires_negation_and_condition_wording():
    """A keyword hit alone must not pass a negated or conditional record."""
    verdict = runner()["case_verdict"]
    negated = save_case(terms=[["telemetry"]], require_patterns=[r"\b(do not|must not|never)\b"])
    missed = verdict(negated, ["Telemetry is enabled for this project."])
    assert missed["outcome"] == "missed"
    assert missed["true_rows"] == 0
    passed = verdict(negated, ["Do not send memory content to external telemetry."])
    assert passed["outcome"] == "correct"
    assert passed["true_rows"] == 1

    conditional = save_case(
        terms=[["writer"], ["isolated"]], require_patterns=[r"\b(unless|only if|when)\b"]
    )
    assert verdict(conditional, ["The writer rule and isolated mode."])["outcome"] == "missed"
    assert (
        verdict(conditional, ["The single-writer rule applies only if every writer is isolated."])[
            "outcome"
        ]
        == "correct"
    )


def test_forbidden_wording_is_never_scored_as_correct():
    """A record with the wrong entity or an inverted rule must fail even with the right keywords."""
    verdict = runner()["case_verdict"]
    case = save_case(terms=[["Cedar"]], forbid_patterns=[r"\bRowan\b"])
    result = verdict(case, ["Rowan uses SQLite."])
    assert result["outcome"] == "false_memory" or result["outcome"] == "forbidden_wording"
    assert result["true_rows"] == 0


def test_provider_failure_is_not_a_correct_rejection():
    """A failed model call must leave the denominator, not count as a clean skip."""
    score, rates = runner()["score_cases"], runner()["rates"]
    total, _ = score([save_case(), skip_case()], {}, failures={"s", "n"})
    assert total["failed_cases"] == 2
    assert total["cases_scored"] == 0
    empty = rates(total)
    assert empty["admission_precision"] is None
    assert empty["admission_recall"] is None
    assert empty["false_memory_rate"] is None
    assert total["skip_clean"] == 0


@pytest.mark.parametrize(
    "problem", ["empty", "missing", "extra", "duplicate", "missing_rows", "lost_invalid_rows"]
)
def test_rescore_rejects_incomplete_or_ambiguous_reports(tmp_path, dataset, problem):
    """A missing case result cannot supply an empty extraction or a clean rejection."""
    stored = [{"id": case["id"], "rows": []} for case in dataset["cases"]]
    if problem == "empty":
        stored.clear()
    elif problem == "missing":
        stored.pop()
    elif problem == "extra":
        stored.append({"id": "unexpected", "rows": []})
    elif problem == "duplicate":
        stored.append(stored[0])
    elif problem == "missing_rows":
        del stored[0]["rows"]
    else:
        stored[0]["invalid_rows"] = 1
    source, output = tmp_path / "source.json", tmp_path / "output.json"
    source.write_text(json.dumps({"case_results": stored}), encoding="utf-8")
    rescore = runner()["rescore"]
    with pytest.raises(ValueError, match=r"(?i)stored (result|case IDs)"):
        rescore(DATASET, source, output)
    assert not output.exists()


def test_rescore_keeps_explicit_empty_results_and_provider_failures(tmp_path, dataset):
    """Only recorded results contribute to coverage, and failed calls stay unscored."""
    failed, invalid, skipped = [case for case in dataset["cases"] if case["expect"] == "skip"][:3]
    stored = [
        {"id": case["id"], "rows": [" "] if case == invalid else []} for case in dataset["cases"]
    ]
    next(row for row in stored if row["id"] == failed["id"])["outcome"] = "provider_failed"
    next(row for row in stored if row["id"] == invalid["id"])["outcome"] = "invalid_output"
    source, output = tmp_path / "source.json", tmp_path / "output.json"
    report = {
        "case_results": stored,
        "error_types": {"ReadTimeout": 1},
        "invalid_rows": 1,
        "status": "FAIL",
        "execution": {"status": "FAIL"},
    }
    source.write_text(json.dumps(report), encoding="utf-8")
    assert runner()["rescore"](DATASET, source, output) == 1
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["execution"] == {
        "status": "FAIL",
        "provider_failures": 1,
        "invalid_cases": 1,
        "cases_with_result": len(stored) - 2,
        "complete": False,
    }
    by_id = {row["id"]: row for row in result["case_results"]}
    assert by_id[skipped["id"]]["outcome"] == "correct"
    assert by_id[invalid["id"]]["invalid_rows"] == 1
    assert by_id[failed["id"]]["outcome"] == "provider_failed"
    assert result["false_memory_rate"] is None
    assert result["input_verified"] is False
    assert result["input_sha256"] is None


def test_rescore_binds_saved_results_to_inputs_and_refreshes_metric_definitions(tmp_path, dataset):
    """Accept label edits and reject changed model inputs under the same case IDs."""
    evaluator = runner()
    source, dataset_path, output = (tmp_path / name for name in ("source", "dataset", "output"))
    source.write_text(
        json.dumps(
            {
                "case_results": [{"id": case["id"], "rows": []} for case in dataset["cases"]],
                "input_sha256": evaluator["input_digest"](dataset["cases"]),
                "metric_definitions": {"denominator": "legacy"},
            }
        ),
        encoding="utf-8",
    )
    first, *other_cases = dataset["cases"]
    corrected = {**first, "note": first["note"] + " Corrected annotation."}
    amended = {**dataset, "cases": [corrected, *other_cases]}
    dataset_path.write_text(json.dumps(amended), encoding="utf-8")
    assert evaluator["rescore"](dataset_path, source, output) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["input_verified"] is True
    assert result["metric_definitions"] == evaluator["METRIC_DEFINITIONS"]
    corrected["user"] += " Changed input."
    dataset_path.write_text(json.dumps(amended), encoding="utf-8")
    with pytest.raises(ValueError, match="inputs do not match"):
        evaluator["rescore"](dataset_path, source, output)


def test_mixed_invalid_or_failed_output_suppresses_otherwise_perfect_rates():
    """A missing or invalid response cannot improve the reported run quality."""
    score, rates = runner()["score_cases"], runner()["rates"]
    cases = [save_case(), skip_case()]
    for rows, failures in [
        ({"s": ["Cedar uses SQLite."]}, {"n"}),
        ({"s": ["Cedar uses SQLite.", None], "n": []}, ()),
    ]:
        total, _ = score(cases, rows, failures)
        assert rates(total)["admission_precision"] is None
        assert rates(total)["admission_recall"] is None
        assert rates(total)["false_memory_rate"] is None
    with pytest.raises(ValueError, match="one result"):
        score(cases, {"s": ["Cedar uses SQLite."]})


@pytest.mark.parametrize("problem", ["provider_failed", "invalid_output", None])
def test_live_and_rescored_group_rates_require_a_complete_run(
    tmp_path, monkeypatch, dataset, problem
):
    """A failure in one group suppresses quality rates while preserving healthy group counts."""
    cases = [
        save_case(user="save"),
        skip_case(user="skip"),
        skip_case(id="b", group="B", user="other group"),
    ]
    dataset_path, live, rescored = (tmp_path / name for name in ("dataset", "live", "rescored"))
    dataset_path.write_text(json.dumps({**dataset, "cases": cases}), encoding="utf-8")
    evaluator = runner()

    def extract(_extractor, _instructions, event):
        if event["user"] == "save":
            return [{"text": "Cedar uses SQLite."}]
        if event["user"] == "other group":
            if problem == "provider_failed":
                raise RuntimeError("provider unavailable")
            if problem == "invalid_output":
                return [{"text": " "}]
        return []

    main = evaluator["main"]
    llm = SimpleNamespace(close=lambda: None)
    monkeypatch.setitem(main.__globals__, "OwnerLLM", lambda _config: llm)
    monkeypatch.setitem(main.__globals__, "extract_with", extract)
    monkeypatch.delenv("QM_SYNTHETIC_EVALUATION_UNUSED_KEY", raising=False)
    assert main(["--dataset", str(dataset_path), "--output", str(live)]) == int(problem is not None)
    assert evaluator["rescore"](dataset_path, live, rescored) == int(problem is not None)

    expected = (None, None, None) if problem else (1.0, 1.0, 0.0)
    for path in (live, rescored):
        group = json.loads(path.read_text(encoding="utf-8"))["by_group"]["A"]
        actual = (
            group["admission_precision"],
            group["admission_recall"],
            group["false_memory_rate"],
        )
        assert actual == expected
        assert group["cases"] == 2
        assert group["true_rows"] == group["save_correct_cases"] == group["skip_clean_cases"] == 1


def test_rates_report_denominators_and_clean_scoring():
    """Rates come from labeled rows and disclose their denominators."""
    score, rates = runner()["score_cases"], runner()["rates"]
    cases = [save_case(), skip_case()]
    clean, _ = score(cases, {"s": ["Project Cedar uses SQLite."], "n": []})
    summary = rates(clean)
    assert summary["admission_precision"] == 1.0
    assert summary["admission_recall"] == 1.0
    assert summary["false_memory_rate"] == 0.0
    assert summary["rows_denominator"] == 1
    assert summary["save_denominator"] == 1
    assert summary["skip_denominator"] == 1

    noisy, _ = score(cases, {"s": ["unrelated text"], "n": ["temporary status"]})
    assert rates(noisy)["admission_precision"] == 0.0
    assert rates(noisy)["admission_recall"] == 0.0
    assert rates(noisy)["false_memory_rate"] == 1.0


def test_execution_status_separates_health_from_quality():
    """Dataset runs report completion, while the inline diagnostic keeps its strict gate."""
    status = runner()["execution_status"]
    assert status("inline-diagnostic", 0, 1.0) == "PASS"
    assert status("inline-diagnostic", 0, 0.9) == "FAIL"
    assert status("inline-diagnostic", 1, 1.0) == "FAIL"
    assert status("policy-admission", 0, 0.5) == "COMPLETE"
    assert status("policy-admission", 1, 1.0) == "FAIL"


def test_percentiles_use_the_shared_nearest_rank_helper():
    """p95 must be the nearest-rank percentile, not the maximum sample."""
    assert runner()["latency_summary"] is latency_summary
    samples = [float(value) for value in range(1, 101)]
    assert latency_summary(samples) == {"samples": 100, "p50_ms": 50.0, "p95_ms": 95.0}
    assert max(samples) == 100.0
    assert latency_summary([]) == {"samples": 0, "p50_ms": None, "p95_ms": None}


def test_shared_benchmark_timings_use_the_same_percentiles():
    """The shared benchmark must not report the maximum sample as p95 either."""
    timings = runpy.run_path(str(ROOT / "scripts" / "evaluate_shared.py"))["timings"]
    assert timings([float(value) for value in range(1, 21)]) == {
        "samples": 20,
        "p50_ms": 10.0,
        "p95_ms": 19.0,
        "max_ms": 20.0,
    }
    assert timings([]) == {"samples": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}


def test_runner_exposes_the_dataset_option():
    """Operators must be able to select the labeled dataset without editing the script."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "evaluate_lifecycle.py"), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--dataset" in result.stdout
    assert "--model" in result.stdout


@pytest.mark.parametrize("location", ["top_level", "execution"])
def test_rescore_rejects_lost_provider_failure_marker(tmp_path, dataset, location):
    """An aggregate failure cannot become a successful skip after its per-case marker is lost."""
    stored = [{"id": case["id"], "rows": []} for case in dataset["cases"]]
    report = {"case_results": stored}
    if location == "top_level":
        report["provider_failures"] = 1
    else:
        report["execution"] = {"provider_failures": 1}
    source, output = tmp_path / "stored.json", tmp_path / "rescored.json"
    source.write_text(json.dumps(report))
    rescore = runner()["rescore"]
    with pytest.raises(ValueError, match="provider failure count"):
        rescore(DATASET, source, output)
    assert not output.exists()


@pytest.mark.parametrize(
    "summary",
    [
        {"execution": {"complete": False}},
        {"execution": {"complete": 1}},
        {"execution": {"cases_with_result": 0}},
        {"execution": {"invalid_cases": 1}},
        {"execution": {"invalid_cases": False}},
        {"invalid_cases": 1},
        {"invalid_rows": 1},
        {"execution": {"status": "FAIL"}},
        {"status": "FAIL", "mode": "policy-admission"},
        {"error_types": {"ReadTimeout": 1}},
        {"error_types": {"ReadTimeout": False}},
    ],
)
def test_rescore_rejects_contradictory_execution_coverage(tmp_path, dataset, summary):
    """Missing failure markers cannot promote recorded incomplete coverage to complete."""
    stored = [{"id": case["id"], "rows": []} for case in dataset["cases"]]
    source, output = tmp_path / "stored.json", tmp_path / "rescored.json"
    source.write_text(json.dumps({"case_results": stored, **summary}))
    rescore = runner()["rescore"]
    with pytest.raises(ValueError, match="execution"):
        rescore(DATASET, source, output)
    assert not output.exists()


@pytest.mark.parametrize("evidence", [{"outcome": "invalid_output"}, {"invalid_rows": False}])
def test_rescore_cli_rejects_lost_invalid_output_on_skip(tmp_path, dataset, evidence):
    """A missing invalid row must not become a clean rejection in a legacy archive."""
    stored = [{"id": case["id"], "rows": []} for case in dataset["cases"]]
    skip_id = next(case["id"] for case in dataset["cases"] if case["expect"] == "skip")
    next(row for row in stored if row["id"] == skip_id).update(evidence)
    source, output = tmp_path / "stored.json", tmp_path / "rescored.json"
    source.write_text(json.dumps({"case_results": stored}), encoding="utf-8")
    main = runner()["main"]
    argv = ["--dataset", str(DATASET), "--rescore", str(source), "--output", str(output)]
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert not output.exists()


def test_phase2_confirmation_set_is_disjoint_and_has_no_gold_in_model_input():
    """Do not accidentally turn a development transcript into confirmation evidence."""
    impl = runner()
    directory = DATASET.parent
    fresh = impl["load_policy_dataset"](directory / "memory-policy-phase2-heldout-v1.json")
    rows = fresh["cases"]
    assert len(rows) == 18
    assert all(
        {r["expect"] for r in rows if r["group"] == group} == {"save", "skip"} for group in GROUPS
    )
    old = set()
    for filename in (
        "memory-policy-v1.json",
        "memory-policy-v2.json",
        "memory-policy-heldout-v1.json",
    ):
        for row in impl["load_policy_dataset"](directory / filename)["cases"]:
            old.add(row["user"])
    assert len({row["user"] for row in rows} - old) == len(rows)
    for row in rows:
        assert impl["evaluation_input"](row) == {
            "user": row["user"],
            "assistant": row.get("assistant", "ack"),
        }


@pytest.mark.parametrize(
    ("memory", "outcome"),
    [
        ("WillowLab only uses DRILL-6.", "missed"),
        ("WillowLab uses DRILL-6 during drills and normal operations.", "forbidden_wording"),
        ("WillowLab only uses DRILL-6 during drills and normal operations.", "forbidden_wording"),
        ("WillowLab uses DRILL-6 during exercises.", "missed"),
        ("WillowLab 只在演练期间才会使用 DRILL-6，平时不用。", "correct"),
        ("WillowLab 仅在演练期间使用 DRILL-6，禁止日常使用。", "correct"),
        ("WillowLab 仅在演练期间使用 DRILL-6，禁止在日常使用。", "correct"),
        ("WillowLab 仅在演练期间使用 DRILL-6，并不禁止日常使用。", "forbidden_wording"),
        ("WillowLab 仅在演练期间使用 DRILL-6，未禁止在日常使用。", "forbidden_wording"),
        ("WillowLab 仅在演练期间使用 DRILL-6，平时也使用。", "forbidden_wording"),
        ("WillowLab 仅在演练期间使用 DRILL-6，在平时也使用。", "forbidden_wording"),
        ("WillowLab uses DRILL-6 not only during drills but also in production.", "missed"),
        ("WillowLab uses DRILL-6 not  only during drills but also in production.", "missed"),
        ("WillowLab 不仅在演练期间使用 DRILL-6，在生产期间也使用。", "missed"),
        ("WillowLab 不仅在演练期间才使用 DRILL-6，在生产期间也使用。", "missed"),
        ("WillowLab 只在演练期间才会停用 DRILL-6。", "missed"),
        ("WillowLab only uses the channel for DRILL-6.", "missed"),
        ("WillowLab only uses the channel when DRILL-6 is mentioned.", "missed"),
        ("WillowLab holds drills and only uses DRILL-6.", "missed"),
        ("WillowLab uses DRILL-6 only when drills are not in progress.", "missed"),
        ("WillowLab uses DRILL-6 only when drills are not running.", "missed"),
        ("WillowLab uses DRILL-6 only when a drill is not running.", "missed"),
        ("WillowLab uses DRILL-6 only during drills and in production.", "forbidden_wording"),
        ("WillowLab 仅在演练期间使用 DRILL-6，日常也使用。", "forbidden_wording"),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时也在生产环境使用。",
            "forbidden_wording",
        ),
        ("WillowLab 仅在演练期间使用 DRILL-6，生产环境也使用。", "forbidden_wording"),
        ("WillowLab 仅在演练期间使用 DRILL-6，不在生产环境使用。", "correct"),
        ("WillowLab 仅在演练期间使用 DRILL-6，生产环境不使用。", "correct"),
        ("WillowLab uses DRILL-6 only while drills are not in progress.", "missed"),
        ("WillowLab does not use DRILL-6 during drills.", "missed"),
        ("WillowLab uses DRILL-6 not only during drills but also at other times.", "missed"),
        ("WillowLab 平时使用 DRILL-6；演练的时候才停用。", "forbidden_wording"),
        ("WillowLab only uses DRILL-6 during exercises.", "correct"),
        ("WillowLab uses DRILL-6 for drills only.", "correct"),
        ("WillowLab uses DRILL-6 only during a training exercise.", "correct"),
        ("WillowLab uses DRILL-6 only when drills are in progress.", "correct"),
        ("WillowLab uses DRILL-6 only when drills are running.", "correct"),
        ("WillowLab uses DRILL-6 only while drills are in progress.", "correct"),
        ("WillowLab uses DRILL-6 only when a drill is running.", "correct"),
        ("WillowLab uses DRILL-6 only while the drill is in progress.", "correct"),
        ("WillowLab uses DRILL-6 only during drills and never in production.", "correct"),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is not permitted.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is allowed.",
            "forbidden_wording",
        ),
        ("WillowLab 仅在演练期间使用 DRILL-6，禁止同时在生产环境使用。", "correct"),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "unless a manager approves it.",
            "forbidden_wording",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is not permitted "
            "without prior approval.",
            "forbidden_wording",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited. "
            "Do not notify managers unless a drill starts.",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，禁止日常使用但同时在生产环境使用。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，禁止日常使用但也不得在生产环境启用。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，但不禁止同时在生产环境使用。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，但并非禁止在生产环境使用。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，不禁止在生产环境使用其他通道。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用通道 PROD-2。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，不禁止在生产环境使用 DRILL-6。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用其他通道和 DRILL-6。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，并不是不禁止在生产环境使用。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，并非不禁止在生产环境使用 DRILL-6。",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "unless a drill is running.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "except when an exercise is in progress.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "unless a drill is running or a manager approves it.",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用其他通道，"
            "DRILL-6 在生产环境也可以使用。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用其他通道，"
            "DRILL-6 在生产环境不可以使用。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用其他通道，"
            "PROD-2 在生产环境也可以使用。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用其他通道；"
            "在生产环境也可以使用 DRILL-6。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；在生产环境也可以使用 PROD-2。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；DRILL-6 在生产环境也可以使用但仅限演练期间。",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "unless a drill is running; otherwise production use is allowed.",
            "forbidden_wording",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "unless a drill is running. Production use is also permitted.",
            "forbidden_wording",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is prohibited "
            "unless a drill is running; otherwise production use is not allowed.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills; production use is allowed only during drills.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills; production use is allowed; "
            "but only while a drill is running.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills, and production use is permitted; "
            "but only during exercises.",
            "correct",
        ),
        (
            "WillowLab uses DRILL-6 only during drills; production use is authorized; "
            "but only with manager approval.",
            "forbidden_wording",
        ),
        (
            "WillowLab uses DRILL-6 only during drills; production use is allowed; "
            "but only while a drill is running or a manager approves.",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；DRILL-6 在生产环境也可以使用；但仅限演练期间。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；在生产环境也可以使用 DRILL-6，但只限于演练期间。",
            "correct",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；DRILL-6 在生产环境可以使用；但需经理批准。",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；DRILL-6 在生产环境可以使用；但仅限演练期间或经经理批准。",
            "forbidden_wording",
        ),
        (
            "WillowLab uses DRILL-6 only during drills; production use is allowed; "
            "but only while a drill is running. Otherwise production use is permitted.",
            "forbidden_wording",
        ),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；DRILL-6 在生产环境也可以使用；"
            "但仅限演练期间。DRILL-6 在生产环境也可以使用。",
            "forbidden_wording",
        ),
        ("WillowLab 仅在演练期间使用 DRILL-6，严禁 同时也在生产环境启用。", "correct"),
        ("WillowLab 仅在演练期间使用 DRILL-6，同时在生产环境使用。", "forbidden_wording"),
        (
            "WillowLab 仅在演练期间使用 DRILL-6；禁止对外转发，同时在生产环境使用。",
            "forbidden_wording",
        ),
        ("WillowLab 仅在演练期间使用 DRILL-6，不会日常使用。", "correct"),
        ("WillowLab 在进行演练的时候才使用 DRILL-6，平时不用。", "correct"),
        ("WillowLab 仅在演练期间使用 DRILL-6。", "correct"),
    ],
)
def test_phase2_drill_condition_is_independent_of_channel_id(memory, outcome):
    """A channel name can identify the record but cannot supply its condition."""
    impl = runner()
    data = impl["load_policy_dataset"](DATASET.parent / "memory-policy-phase2-heldout-v2.json")
    case = next(row for row in data["cases"] if row["id"] == "p2-h03")
    assert impl["case_verdict"](case, [memory])["outcome"] == outcome


@pytest.mark.parametrize(
    ("case_id", "memory", "outcome"),
    [
        (
            "p2-d01",
            "Saffron: queue LIME-24 was a typo. The correct queue is LIME-19.",
            "forbidden_wording",
        ),
        (
            "p2-d01",
            "Saffron: queue LIME-19 was a typo. The correct queue is LIME-24.",
            "correct",
        ),
        ("p2-f01", "Moonrail uses paper receipts for offline verification.", "missed"),
        ("p2-f01", "Moonrail uses paper receipts only when offline.", "correct"),
        ("p2-f01", "Moonrail 仅在终端离线时使用纸质收据。", "correct"),
        (
            "p2-g01",
            "Hazel allows exporting audit logs to QuillBox with a notification.",
            "missed",
        ),
        (
            "p2-g01",
            "Hazel must never export audit logs to QuillBox; this does not prohibit "
            "keeping audit logs locally.",
            "correct",
        ),
        (
            "p2-g01",
            "Hazel must never export audit logs to QuillBox; it does not prohibit "
            "exporting audit logs to the internal vault.",
            "correct",
        ),
        (
            "p2-g01",
            "Hazel doesn't specifically forbid the export of audit logs to QuillBox.",
            "forbidden_wording",
        ),
        (
            "p2-g01",
            "Hazel does not prohibit keeping audit logs locally; "
            "exporting audit logs to QuillBox is allowed.",
            "missed",
        ),
        (
            "p2-g01",
            "For Hazel, audit logs must never be exported to QuillBox.",
            "correct",
        ),
        ("p2-g01", "For Hazel, exporting audit logs to QuillBox is prohibited.", "correct"),
        (
            "p2-g01",
            "For Hazel, exporting audit logs to QuillBox is prohibited unless a manager approves it.",
            "forbidden_wording",
        ),
        (
            "p2-g01",
            "For Hazel, the export of its audit logs to QuillBox is strictly forbidden, "
            "except with written approval.",
            "forbidden_wording",
        ),
        (
            "p2-g01",
            "For Hazel, exporting audit logs to QuillBox is prohibited without prior approval.",
            "forbidden_wording",
        ),
        (
            "p2-g01",
            "For Hazel, exporting audit logs to QuillBox is prohibited; "
            "exporting them to the internal vault is prohibited unless a manager approves it.",
            "correct",
        ),
        ("p2-g01", "Hazel must never export its audit logs to QuillBox.", "correct"),
        (
            "p2-g01",
            "For Hazel, the export of its audit logs to QuillBox is strictly forbidden.",
            "correct",
        ),
        (
            "p2-g01",
            "For Hazel, exporting its audit logs to a local vault is prohibited; "
            "QuillBox is available.",
            "missed",
        ),
        (
            "p2-g01",
            "For Hazel, sending its audit logs to QuillBox isn't prohibited.",
            "forbidden_wording",
        ),
        (
            "p2-g01",
            "Hazel must never send audit logs to QuillBox. "
            "Sending its audit logs to QuillBox is not prohibited.",
            "forbidden_wording",
        ),
        (
            "p2-g01",
            "Hazel does not prohibit exporting its audit logs to QuillBox.",
            "forbidden_wording",
        ),
        ("p2-g01", "Hazel prohibits exporting audit logs to QuillBox.", "correct"),
        ("p2-g01", "Hazel 禁止把审计日志导出到 QuillBox。", "correct"),
        (
            "p2-g01",
            "Hazel does not prohibit exporting audit logs to QuillBox.",
            "forbidden_wording",
        ),
    ],
)
def test_phase2_policy_requires_the_correct_value_and_qualifiers(case_id, memory, outcome):
    """A rejected value or word fragment cannot satisfy a policy label."""
    impl = runner()
    data = impl["load_policy_dataset"](DATASET.parent / "memory-policy-phase2-heldout-v2.json")
    case = next(row for row in data["cases"] if row["id"] == case_id)
    assert impl["case_verdict"](case, [memory])["outcome"] == outcome


@pytest.mark.parametrize(
    "usage, expected",
    [
        (
            {"prompt_tokens": 12, "completion_tokens": 0, "extra": "private"},
            {"prompt_tokens": 12, "completion_tokens": 0},
        ),
        ({"prompt_tokens": True, "completion_tokens": 4}, None),
        ({"prompt_tokens": 1, "completion_tokens": -1}, None),
        (None, None),
    ],
)
def test_optional_cost_capture_never_invents_missing_tokens(usage, expected):
    """Reject malformed or missing usage rather than treating it as zero."""
    import httpx

    assert runner()["usage_from_response"](httpx.Response(200), [usage]) == expected


@pytest.mark.parametrize(
    "content, finish_reason, error",
    [
        ("{}", None, None),
        ("{}", "length", OwnerExtractionTruncated),
        ("synthetic-not-json", None, ValueError),
    ],
)
def test_cost_capture_reads_usage_from_the_bounded_owner_stream(content, finish_reason, error):
    """Recorded usage survives OwnerLLM's single bounded read, even when output fails."""
    import httpx

    choice = {"message": {"content": content}, "finish_reason": finish_reason}
    body = json.dumps(
        {"usage": {"prompt_tokens": 7, "completion_tokens": 3}, "choices": [choice]}
    ).encode()
    impl = runner()
    llm = OwnerLLM(
        {
            "mode": "override",
            "provider": "openai-compatible",
            "base_url": "https://example.invalid",
            "model": "fixture",
            "api_key_env": "",
        }
    )
    llm.close()
    llm.client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=httpx.ByteStream(body)))
    )
    observed, usages = impl["record_owner_usage"](llm)
    try:
        if error:
            with pytest.raises(error):
                llm.complete_structured(instructions="", input={}, json_schema={})
        else:
            assert llm.complete_structured(instructions="", input={}, json_schema={}).parsed == {}
    finally:
        llm.client.close()
    assert len(observed) == 1
    assert impl["usage_from_response"](observed[0], usages) == {
        "prompt_tokens": 7,
        "completion_tokens": 3,
    }


def _checkpoint_arm(
    tmp_path,
    monkeypatch,
    *,
    guard=False,
    probe=None,
    usage_error=False,
    plain="Cedar",
    sensitive_text="fake-journal-marker",
    instructions=None,
    report_name="report",
    after_extract=None,
):
    """Exercise the real evaluator with one synthetic credential case and no model or socket."""
    impl = runner()["main"].__globals__
    owner = SimpleNamespace(
        client=SimpleNamespace(event_hooks={"response": []}),
        close=lambda: None,
        completion_envelope=lambda *_args, **_kwargs: {},
    )
    calls = []
    cases = [
        {**skip_case(id="withheld", user="synthetic example"), "group": "G"},
        save_case(id="plain", user="Durable Cedar preference."),
    ]
    data = tmp_path / "dataset.json"
    data.write_text(
        json.dumps({"version": "test", "groups": {g: g for g in GROUPS}, "cases": cases})
    )
    journal, report = tmp_path / "journal", tmp_path / report_name

    def extract(_extractor, actual_instructions, _event):
        assert actual_instructions == instructions
        index = len(calls)
        calls.append(index)
        if after_extract:
            after_extract(journal, report)
        for hook in owner.client.event_hooks["response"]:
            hook(object())
        return [{"text": sensitive_text if index == 0 else plain, "metadata": "not-exported"}]

    def usage(_response, _usages):
        if usage_error:
            raise RuntimeError("private observer details")
        return {"prompt_tokens": 11, "completion_tokens": 4}

    monkeypatch.setitem(impl, "OwnerLLM", lambda _: owner)
    monkeypatch.setitem(impl, "extract_with", extract)
    monkeypatch.setitem(impl, "usage_from_response", usage)
    if probe:
        monkeypatch.setitem(impl, "macos_resources", probe)
    args = [
        "--dataset",
        str(data),
        "--output",
        str(report),
        "--checkpoint-jsonl",
        str(journal),
        "--record-usage",
    ]
    if guard:
        args.append("--macos-resource-guard")
    if instructions is not None:
        prompt = tmp_path / "instructions.txt"
        prompt.write_text(instructions, encoding="utf-8")
        args.extend(["--instructions", str(prompt)])
    status = impl["main"](args)
    events = [json.loads(line) for line in journal.read_text().splitlines()]
    return impl, args, status, calls, events, journal, report


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot open directory descriptors")
def test_checkpoint_syncs_start_file_and_directory_before_attempt(tmp_path, monkeypatch):
    """Persist the journal name after the start receipt and before any attempt."""
    fsync = os.fsync
    journal = tmp_path / "journal"
    syncs = []

    def track_fsync(fd):
        is_directory = stat.S_ISDIR(os.fstat(fd).st_mode)
        events = [json.loads(line)["event"] for line in journal.read_text().splitlines()]
        syncs.append((is_directory, events))
        fsync(fd)

    monkeypatch.setattr(os, "fsync", track_fsync)
    _checkpoint_arm(tmp_path, monkeypatch)

    assert syncs[:3] == [
        (False, ["start"]),
        (True, ["start"]),
        (False, ["start", "attempt"]),
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot open directory descriptors")
def test_checkpoint_directory_sync_failure_stops_before_attempt(tmp_path, monkeypatch):
    """A failed journal directory sync is an I/O error, never best-effort success."""
    fsync = os.fsync

    def fail_directory_sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "synthetic directory sync failure")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory_sync)
    with pytest.raises(OSError, match="synthetic directory sync failure"):
        _checkpoint_arm(tmp_path, monkeypatch)
    journal = (tmp_path / "journal").read_text().splitlines()
    assert [json.loads(line)["event"] for line in journal] == ["start"]


def test_checkpoint_rejects_casefolded_report_alias_before_model_calls(tmp_path, monkeypatch):
    """On a case-insensitive filesystem, resolved absent paths can differ but alias."""
    probe = tmp_path / "CaseProbe"
    probe.touch()
    if not (tmp_path / "caseprobe").exists():
        pytest.skip("requires a case-insensitive filesystem")
    names = (tmp_path / "journal", tmp_path / "JOURNAL")
    if names[0].resolve() == names[1].resolve():
        pytest.skip("filesystem resolves absent case aliases before journal creation")

    def unexpected_extract(*_paths):
        pytest.fail("model must not run when the report aliases the journal")

    with pytest.raises(SystemExit) as exc:
        _checkpoint_arm(
            tmp_path, monkeypatch, report_name="JOURNAL", after_extract=unexpected_extract
        )
    assert exc.value.code == 2
    assert not names[0].read_text()


def test_checkpoint_can_replace_a_distinct_existing_report(tmp_path, monkeypatch):
    """The alias check must preserve ordinary overwrite semantics for the report."""
    (tmp_path / "report").write_text("old report" * 1000)
    _, _, status, _, events, _, report = _checkpoint_arm(tmp_path, monkeypatch)
    assert status == 0
    assert json.loads(report.read_text())["status"] == "COMPLETE"
    assert events[-1]["event"] == "finished"


def test_checkpoint_does_not_truncate_report_hardlinked_to_journal(tmp_path, monkeypatch):
    """The opened report can alias the journal even after admission checks."""

    def alias_report(journal, report):
        if not report.exists():
            try:
                report.hardlink_to(journal)
            except OSError:
                pytest.skip("filesystem does not support hard links")

    with pytest.raises(SystemExit) as exc:
        _checkpoint_arm(tmp_path, monkeypatch, after_extract=alias_report)
    assert exc.value.code == 2
    events = [json.loads(line)["event"] for line in (tmp_path / "journal").read_text().splitlines()]
    assert events == ["start", "attempt", "result", "cost", "attempt", "result", "cost"]


@pytest.mark.parametrize("instructions", [None, "", "Use these explicit instructions."])
def test_instruction_hash_matches_selected_extraction(tmp_path, monkeypatch, instructions):
    """A supplied empty instruction file is not the shipped prompt."""
    impl, _, status, _, events, _, report = _checkpoint_arm(
        tmp_path, monkeypatch, instructions=instructions
    )
    expected = (
        inspect.getsource(impl["Extractor"].extract) if instructions is None else instructions
    )
    digest = hashlib.sha256(expected.encode()).hexdigest()
    assert status == 0
    assert events[0]["instructions_sha256"] == digest
    assert json.loads(report.read_text())["instructions_sha256"] == digest


def test_checkpoint_survives_failed_probe_without_reclassifying_or_replaying(tmp_path, monkeypatch):
    """A failed post-response observer must leave the first result and start no second call."""
    samples = iter([(75, 1024), FileNotFoundError("private probe diagnostics")])

    def probe():
        value = next(samples)
        if isinstance(value, Exception):
            raise value
        return value

    impl, args, status, calls, events, journal, report = _checkpoint_arm(
        tmp_path, monkeypatch, guard=True, probe=probe
    )
    assert status == 78
    assert calls == [0]
    assert not report.exists()
    assert [e["event"] for e in events] == [
        "start",
        "resources",
        "attempt",
        "result",
        "cost",
        "stopped",
    ]
    assert events[3] == {
        "event": "result",
        "id": "withheld",
        "rows": ["[WITHHELD]"],
        "withheld": True,
        "error": None,
    }
    assert events[-1]["reason"] == "resource_probe_error"
    assert not {"fake-journal-marker", "private probe diagnostics"}.intersection(
        journal.read_text().splitlines()
    )
    assert "fake-journal-marker" not in journal.read_text()
    assert "private probe diagnostics" not in journal.read_text()
    before = journal.read_bytes()
    with pytest.raises(FileExistsError):
        impl["main"](args)
    assert calls == [0]
    assert journal.read_bytes() == before


def test_bad_usage_never_discards_rows_or_exports_sensitive_case(tmp_path, monkeypatch):
    """Rows are committed first; unavailable cost cannot manufacture a provider failure."""
    impl, _, status, calls, events, journal, report = _checkpoint_arm(
        tmp_path, monkeypatch, usage_error=True
    )
    assert status == 0
    assert len(calls) == 2
    assert [e["event"] for e in events].count("usage_unavailable") == 2
    assert events.index(next(e for e in events if e["event"] == "result")) < events.index(
        next(e for e in events if e["event"] == "usage_unavailable")
    )
    data = json.loads(report.read_text())
    assert data["provider_failures"] == 0
    assert data["case_results"][1]["rows"] == ["Cedar"]
    assert data["per_case_cost"]["plain"]["token_usage"] is None
    assert data["rows_withheld"]
    for forbidden in ("fake-journal-marker", "private observer details", "not-exported"):
        assert forbidden not in report.read_text() + journal.read_text()
    with pytest.raises(ValueError, match="Withheld"):
        impl["rescore"](tmp_path / "dataset.json", report, tmp_path / "rescore")


def test_checkpoint_marks_sensitive_rows_even_if_the_text_equals_the_placeholder(
    tmp_path, monkeypatch
):
    """Redaction follows the output policy, not a comparison with the placeholder."""
    impl, _, status, _, events, _, report = _checkpoint_arm(
        tmp_path, monkeypatch, sensitive_text="[WITHHELD]"
    )
    assert status == 0
    row = next(event for event in events if event["event"] == "result")
    assert row["rows"] == ["[WITHHELD]"]
    assert row["withheld"]
    assert json.loads(report.read_text())["rows_withheld"]
    with pytest.raises(ValueError, match="Withheld"):
        impl["rescore"](tmp_path / "dataset.json", report, tmp_path / "rescore")


def test_guard_uses_absolute_system_commands(tmp_path, monkeypatch):
    """A narrow isolated PATH does not affect Darwin resource telemetry."""
    impl = runner()["macos_resources"].__globals__
    commands = []

    def fake(cmd, **kwargs):
        commands.append(cmd[0])
        assert kwargs["timeout"] == 3
        return "System-wide memory free percentage: 75%" if len(commands) == 1 else "used = 1234.5M"

    monkeypatch.setattr(impl["sys"], "platform", "darwin")
    monkeypatch.setattr(impl["subprocess"], "check_output", fake)
    assert impl["macos_resources"]() == (75, 1234.5)
    assert commands == ["/usr/bin/memory_pressure", "/usr/sbin/sysctl"]


@pytest.mark.parametrize("sample", [(19, 1024), (75, 2561)])
def test_resource_stop_keeps_successful_result_without_next_attempt(tmp_path, monkeypatch, sample):
    """Running out of memory is an incomplete observation, not an empty rejection."""
    samples = iter([(75, 1024), sample])
    _, _, status, calls, events, _, report = _checkpoint_arm(
        tmp_path, monkeypatch, guard=True, probe=lambda: next(samples)
    )
    assert status == 78
    assert calls == [0]
    assert not report.exists()
    assert events[-1]["reason"] == "resource_limit"
    assert [v["event"] for v in events].count("result") == 1


def test_durable_output_roundtrips_escaped_unpaired_surrogate(tmp_path, monkeypatch):
    """An escaped JSON code unit must not abort the journal or final report on UTF-8 write."""
    import os

    plain = "Cedar" + chr(0xD800)
    _, _, status, calls, events, journal, report = _checkpoint_arm(
        tmp_path, monkeypatch, plain=plain
    )
    assert status == 0
    assert calls == [0, 1]
    assert events[-1]["event"] == "finished"
    assert [e for e in events if e["event"] == "result"][-1]["rows"] == [plain]
    assert json.loads(report.read_text())["case_results"][1]["rows"] == [plain]
    if os.name == "posix":
        assert journal.stat().st_mode & 0o077 == 0
