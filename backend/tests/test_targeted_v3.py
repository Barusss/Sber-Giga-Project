import copy
import json
from collections import Counter

import pytest

from app.benchmarks.targeted import EXPANDED_DATASET, fixture, run_case, run_targeted, score_answer
from app.benchmarks.targeted_corpus import validate_corpus


def corpus():
    return json.loads(EXPANDED_DATASET.read_text())


def test_complete_corpus_and_split_balance():
    data = corpus()
    validate_corpus(data)
    cases = data["cases"]
    assert len(cases) == 200
    assert len({c["family"] for c in cases}) == 50
    assert Counter((c["split"], bool(c["acceptable_plans"][0])) for c in cases) == {
        ("development", True): 24, ("development", False): 16,
        ("evaluation", True): 92, ("evaluation", False): 68}
    assert {call["name"] for c in cases for plan in c["acceptable_plans"] for call in plan} == {
        "search_claim_evidence", "get_candidate_context", "verify_params"}
    result = run_targeted(split="all", dataset_path=EXPANDED_DATASET)
    assert result["schema_version"] == 4
    assert result["task_success"]["passed"] == result["strict_task_success"]["passed"] == 200
    assert result["tool_calling"]["correct_percent"] == 100
    assert result["tool_calling"]["expected_calls"] == 132
    assert result["latency"]["count"] == 200
    numeric = result["numeric_verifier_diagnostics"]
    assert numeric["checked"] == numeric["agreed"] == 24
    assert numeric["status_counts"] == {"match": 8, "mismatch": 8, "unknown": 8}
    assert not numeric["disagreements"]
    assert sum(c["total"] for c in result["breakdowns"]["category"].values()) == 200


def test_alternative_plans_replay_on_actual_dispatcher():
    for case in corpus()["cases"]:
        if len(case["acceptable_plans"]) > 1:
            for index in range(len(case["acceptable_plans"])):
                result = run_case(case, reference_plan=index, reference_answer=index)
                assert result["strict_task_success"], case["id"]


def test_grounding_and_gold_do_not_leak():
    case = next(c for c in corpus()["cases"] if len(c["acceptable_plans"]) > 1)
    dispatcher, packet, literal = fixture(case)
    assert set(packet) == {"claim_id", "claim", "candidates", "more_candidate_claim_ids"}
    for answer in case["expected_answers"]:
        assert not score_answer(case, literal, packet, [], answer)
    call = case["acceptable_plans"][1][0]
    reports = [{"name": call["name"], "success": True,
                "result": dispatcher.execute(call["name"], json.dumps(call["arguments"]))}]
    assert score_answer(case, literal, packet, reports, case["expected_answers"][1])
    wrong = {**case["expected_answers"][1], "quote": "неверная цитата"}
    assert not score_answer(case, literal, packet, reports, wrong)


def test_native_and_assisted_credit_are_separate():
    case = next(c for c in corpus()["cases"] if c["category"] == "context_conflicts")
    class Client:
        def complete_tool_selection(self, **kw):
            return {"content": '{"no_tools":true}'}
        def complete_json(self, **kw):
            final = json.loads(kw["user_prompt"])
            assert all("correct" not in r for r in final["tool_results"])
            return case["expected_answers"][0]
    result = run_case(case, Client())
    assert result["task_success"]
    assert not result["strict_task_success"]
    assert result["tool_calling"]["successful_matching_calls"] == 0
    assert result["tool_calling"]["orchestrator_matching_calls"] == 1


def test_invalid_scope_and_split_rejected():
    data = corpus()
    case = next(c for c in data["cases"] if c["acceptable_plans"][0])
    wrong = copy.deepcopy(data)
    broken = next(c for c in wrong["cases"] if c["id"] == case["id"])
    broken["acceptable_plans"][0][0]["arguments"]["claim_id"] = "foreign"
    with pytest.raises(ValueError, match="invalid tool scope"):
        validate_corpus(wrong)
    data["cases"][1]["split"] = "evaluation"
    with pytest.raises(ValueError, match="family leakage"):
        validate_corpus(data)
