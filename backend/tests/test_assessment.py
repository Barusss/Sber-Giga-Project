import copy

import pytest

from app.requirements.assessment import classify_assessment, with_assessments, assessment_counts
from app.benchmarks.metrics import assisted_review_metrics


def item(verdict="fulfilled", **condition):
    return {"id": "v", "requirement": {"id": "r"}, "status": verdict, "automatic_status": verdict,
            "validation_details": {"pipeline": "znp_first_conservative",
                "matches": [{"link_id": "e", "relation": "supports", "tu_quote": "ТУ",
                             "quote": "ЗнП", "tu_fragment_id": "t", "fragment_id": "z"}],
                "obligation_coverage": [{"checked": True, "status": "fulfilled",
                    "evidence_ids": ["e"], "model_covered": True, "model_object_consistent": True,
                    **condition}], "contradiction_audit": {"complete": True}}}


@pytest.mark.parametrize("status,condition,outcome", [
    ("fulfilled", {}, "substantiated"),
    ("needs_review", {"status": "needs_review", "blocking_reasons": ["scope_unresolved"]}, "probable"),
    ("needs_review", {"status": "needs_review", "blocking_reasons": ["parameter:missing"]}, "partial"),
    ("fulfilled", {"semantic_diagnostics": ["approval_party_mismatch"]}, "contradiction"),
    ("needs_review", {"status": "needs_review", "blocking_reasons": ["object_mismatch"]}, "no_evidence"),
    ("needs_review", {"status": "needs_review", "blocking_reasons": ["technical_action_target_mismatch"]}, "no_evidence"),
    ("needs_review", {"status": "needs_review", "obligation_param_check": {"comparison_status": "mismatch"}}, "no_evidence"),
    ("needs_review", {"checked": False}, "incomplete"),
    ("needs_review", {"evidence_ids": ["invented"]}, "no_evidence"),
    ("needs_review", {"status": "needs_review", "model_covered": False}, "no_evidence"),
])
def test_assessment(status, condition, outcome):
    assert classify_assessment(item(status, **condition))["outcome"] == outcome


def test_partial_independent_conditions():
    row = item("needs_review")
    row["validation_details"]["obligation_coverage"].append(
        {"checked": True, "status": "needs_review", "model_covered": False, "evidence_ids": []})
    assert classify_assessment(row)["outcome"] == "partial"


def test_incomplete_execution_preserves_evidence():
    row = item()
    result = with_assessments({"checked_requirements": [row], "trace_info": {"assessment_state": "incomplete"}})
    assessment = result["checked_requirements"][0]["assessment"]
    assert assessment["outcome"] == "incomplete"
    assert assessment["relevant_evidence_count"] == 1


def test_human_override_and_saved_snapshot_independent():
    row = item("needs_review")
    row["status"] = "missing"
    row["is_confirmed_by_human"] = True
    result = {"checked_requirements": [row]}
    original = copy.deepcopy(result)
    enriched = with_assessments(result)
    assert result == original
    assert enriched["checked_requirements"][0]["status"] == "missing"
    assert assessment_counts(enriched["checked_requirements"])["probable"] == 1


def test_legacy_not_assumed_correct():
    assert classify_assessment({"status": "fulfilled"})["outcome"] == "incomplete"


def test_metrics_need_independent_labels_and_evidence():
    r = {"checked_requirements": [item()]}
    assert assisted_review_metrics(r)["task_success"] is None
    assert assisted_review_metrics(r, {"r": {"outcome": "substantiated"}})["task_success"] is None
    wrong = assisted_review_metrics(r, {"r": {"outcome": "probable", "evidence_relevant": False}})
    assert wrong["task_success"] == 0
    assert wrong["false_confirmation_rate"] == 1
    right = assisted_review_metrics(r, {"r": {"outcome": "substantiated", "evidence_relevant": True}})
    assert right["task_success"] == 1
    assert right["false_confirmation_rate"] == 0
    assert assisted_review_metrics(r, {"missing": {"outcome": "no_evidence"}})["task_success"] is None


def test_unrelated_partial_run_does_not_hide_locally_complete_requirements():
    good = item()
    bad = item("needs_review", checked=False)
    empty = item("needs_review", status="uncovered", model_covered=False, evidence_ids=[])
    for row in (good, bad, empty):
        row["validation_details"].update(matching_pending_atom_ids=[], targeted_diagnostics={},
                                         comparison_partial_result={"targeted_unreviewed": 1},
                                         candidate_limit_reached=True)
    bad["validation_details"]["targeted_incomplete"] = True
    result = with_assessments({"checked_requirements": [good, bad, empty],
                               "trace_info": {"assessment_state": "incomplete"}})
    assert [r["assessment"]["outcome"] for r in result["checked_requirements"]] == [
        "substantiated", "incomplete", "no_evidence"]


def test_actual_failed_targeted_is_local_incomplete():
    row = item("needs_review", status="uncovered", model_covered=False, evidence_ids=[])
    row["validation_details"]["targeted_diagnostics"] = {"pairs": [{"status": "budget_deferred"}]}
    assert classify_assessment(row)["outcome"] == "incomplete"


def test_selected_partial_evidence_is_not_absence():
    row = item("needs_review", status="needs_review", model_covered=False,
               blocking_reasons=["model_rejected"])
    row["validation_details"]["matches"][0]["relation"] = "partial"
    assessment = classify_assessment(row)
    assert assessment["outcome"] == "partial"
    assert assessment["relevant_evidence_count"] == 1
    assert assessment["covered_conditions"] == 0
    assert row["automatic_status"] == "needs_review"


@pytest.mark.parametrize("condition, link_change, outcome", [
    ({"model_object_consistent": False}, {}, "no_evidence"),
    ({"blocking_reasons": ["object_mismatch"]}, {}, "no_evidence"),
    ({"evidence_ids": []}, {}, "no_evidence"),
    ({"evidence_ids": ["unknown"]}, {}, "no_evidence"),
    ({}, {"coverage_scope_consistent": False}, "no_evidence"),
    ({}, {"proposed_relation": "conflicts"}, "incomplete"),
    ({}, {"tu_fragment_id": None}, "no_evidence"),
    ({"checked": False}, {}, "incomplete"),
])
def test_partial_evidence_does_not_override_invalid_or_unchecked_evidence(condition, link_change, outcome):
    row = item("needs_review", **{"status": "needs_review", "model_covered": False,
                                 "blocking_reasons": ["model_rejected"], **condition})
    row["validation_details"]["matches"][0].update(relation="partial", **link_change)
    assessment = classify_assessment(row)
    assert assessment["outcome"] == outcome
    assert assessment["covered_conditions"] == 0
