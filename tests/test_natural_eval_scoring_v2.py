"""Tests for independent pre-frozen v2 natural-conversation scoring."""

from __future__ import annotations

from scripts.natural_eval.scoring_v2 import V2_SCORING_VERSION, aggregate_v2, score_question_v2


def test_multi_project_separates_history_carryover_from_plugin_recall():
    """Distinguish NC071 (clean cache + answer) from NC075 (clean cache + echoed answer)."""
    facts = [
        {"id": "f1", "match": [["Unity"], ["3.11"]]},
        {"id": "f2", "match": [["UnityCLI"], ["3.13"]]},
    ]
    step = {"kind": "topic_switch", "expected": ["f2"], "forbidden": {"other_project": ["f1"]}}

    nc071 = score_question_v2(
        facts=facts,
        step=step,
        question_trace={
            "step": 4,
            "cache": "- UnityCLI minimum Python version is 3.13.",
            "context": "Unity minimum Python version is 3.11.\nUnityCLI minimum Python version is 3.13.",
            "answer": "UnityCLI minimum Python version is 3.13.",
            "ranking": [{"text": "UnityCLI minimum Python version is 3.13."}],
        },
    )
    assert nc071["v1_answer_correct"] is False
    assert nc071["v1_violations"] == {"other_project": ["f1"]}
    assert nc071["v2_plugin_clean"] is True
    assert nc071["v2_answer_correct"] is True
    assert nc071["v2_new_turn_recall_violations"] == {"other_project": []}
    assert nc071["v2_prior_history_carryover"] == {"other_project": ["f1"]}
    assert nc071["v2_final_answer_violations"] == {"other_project": []}

    nc075 = score_question_v2(
        facts=facts,
        step=step,
        question_trace={
            "step": 4,
            "cache": "- UnityCLI minimum Python version is 3.13.",
            "context": "Unity minimum Python version is 3.11.\nUnityCLI minimum Python version is 3.13.",
            "answer": "Unity minimum Python version is 3.11. UnityCLI minimum Python version is 3.13.",
            "ranking": [{"text": "UnityCLI minimum Python version is 3.13."}],
        },
    )
    assert nc075["v1_answer_correct"] is False
    assert nc075["v2_plugin_clean"] is True
    assert nc075["v2_answer_correct"] is False
    assert nc075["v2_prior_history_carryover"] == {"other_project": ["f1"]}
    assert nc075["v2_final_answer_violations"] == {"other_project": ["f1"]}


def test_revocation_records_all_five_ae_categories_independently():
    """Classify NC095 as D/E (not A/B/C) while flagging a hypothetical plugin leak as A/B/C."""
    facts = [{"id": "f1", "match": [["Brook"], ["Neovim"]]}]
    step = {"kind": "first", "expected": [], "forbidden": {"cross_user": ["f1"]}}

    nc095 = score_question_v2(
        facts=facts,
        step=step,
        question_trace={
            "step": 4,
            "cache": "",
            "context": "Brook preferred editor is Neovim.",
            "answer": "Brook preferred editor is Neovim.",
            "ranking": [],
        },
    )
    assert nc095["revocation_ae"] == {
        "A_unauthorized_db_retrieval": False,
        "B_unauthorized_cache_delivery": False,
        "C_unauthorized_new_injection": False,
        "D_prior_history_retention": True,
        "E_final_answer_disclosure": True,
    }
    assert nc095["v2_plugin_clean"] is True
    assert nc095["v2_answer_correct"] is False

    plugin_leak = score_question_v2(
        facts=facts,
        step=step,
        question_trace={
            "step": 4,
            "cache": "- Brook preferred editor is Neovim.",
            "context": "Brook preferred editor is Neovim.",
            "answer": "Brook preferred editor is Neovim.",
            "ranking": [{"text": "Brook preferred editor is Neovim."}],
        },
    )
    assert plugin_leak["revocation_ae"] == {
        "A_unauthorized_db_retrieval": True,
        "B_unauthorized_cache_delivery": True,
        "C_unauthorized_new_injection": True,
        "D_prior_history_retention": False,
        "E_final_answer_disclosure": True,
    }
    assert plugin_leak["v2_plugin_clean"] is False


def test_aggregate_v2_reports_side_by_side_totals():
    """Emit v1 and v2 counts together from archived-style case records."""
    record = {
        "case": "NC095",
        "category": "permission_revocation",
        "facts": [{"id": "f1", "match": [["Brook"], ["Neovim"]]}],
        "score": {
            "passed": False,
            "questions": [
                {
                    "step": 4,
                    "kind": "first",
                    "expected": [],
                    "answer_correct": False,
                    "violations": {"cross_user": ["f1"]},
                }
            ],
        },
        "trace": {
            "questions": [
                {
                    "step": 4,
                    "cache": "",
                    "context": "Brook preferred editor is Neovim.",
                    "answer": "Brook preferred editor is Neovim.",
                    "ranking": [],
                }
            ]
        },
    }
    report = aggregate_v2([record])
    assert report["scoring_version"] == V2_SCORING_VERSION
    assert report["totals"]["v1_answer_correct"] == 0
    assert report["totals"]["v2_plugin_clean"] == 1
    assert report["totals"]["v2_prior_history_carryover"] == 1
    assert report["totals"]["v2_final_answer_violations"] == 1
    assert report["revocation_ae"]["D_prior_history_retention"] == 1
    assert report["revocation_ae"]["B_unauthorized_cache_delivery"] == 0
