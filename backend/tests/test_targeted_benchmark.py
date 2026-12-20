import json
from app.benchmarks.targeted import DATASET, fixture, run_case, run_targeted


def test_all_reference_cases_use_real_dispatcher():
    result = run_targeted(split="all")
    assert result["case_count"] == 40
    assert result["task_success"]["passed"] == 40
    assert result["tool_calling"]["correct_percent"] == 100
    assert result["latency"]["count"] == 40
    assert result["mode"] == "reference"


def test_search_evidence_not_in_initial_packet():
    case = json.loads(DATASET.read_text())["cases"][0]
    dispatcher, packet, literal = fixture(case)
    assert case["atom_id"] not in [c["atom_id"] for c in packet["candidates"]]
    result = dispatcher.execute("search_claim_evidence", json.dumps({"claim_id": case["claim_id"]}))
    assert any(c["text"] == literal for c in result["candidates"])


def test_wrong_tool_and_omission_are_not_success():
    case = json.loads(DATASET.read_text())["cases"][0]
    class Client:
        def complete_tool_selection(self, **kw):
            return {"content": json.dumps({"relation": "supports", "atom_id": case["atom_id"], "quote": case["claim"]})}
    result = run_case(case, Client())
    assert not result["task_success"]
    assert result["tool_calling"]["requested_calls"] == 0


def test_common_success_requires_disclosed_literal_and_explicit_null():
    from app.benchmarks.targeted import score_answer
    cases = json.loads(DATASET.read_text())["cases"]
    case = next(c for c in cases if c["category"] == "context")
    dispatcher, packet, literal = fixture(case)
    answer = {"relation": "supports", "atom_id": case["atom_id"], "quote": literal}
    assert not score_answer(case, literal, packet, [], answer)
    args = case["acceptable_calls"][0]["arguments"]
    report = {"name": "get_candidate_context", "success": True,
              "result": dispatcher.execute("get_candidate_context", json.dumps(args))}
    assert score_answer(case, literal, packet, [report], answer)
    wrong = next(c for c in cases if c["category"] == "objects")
    _, packet, literal = fixture(wrong)
    assert not score_answer(wrong, literal, packet, [], {"relation": "no_link", "quote": ""})


def test_without_tools_uses_same_packet_and_no_tool_denominator():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "no_tool")
    _, packet, literal = fixture(case)
    class Client:
        def complete_json(self, **kw):
            assert json.loads(kw["user_prompt"]) == packet
            return {"relation": "supports", "atom_id": case["atom_id"], "quote": literal}
    result = run_case(case, Client(), tools_enabled=False)
    assert result["task_success"]
    assert result["strict_task_success"] is None
    assert result["tool_calling"]["expected_calls"] == 0


def test_common_and_strict_success_are_separate():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "units_ranges")
    _, _, literal = fixture(case)
    class Client:
        def complete_tool_selection(self, **kw):
            return {"content": json.dumps({"relation": "supports", "atom_id": case["atom_id"], "quote": literal})}
    result = run_case(case, Client())
    assert result["task_success"]
    assert not result["strict_task_success"]


def test_tool_selection_prompt_exposes_available_claims_not_hidden_evidence():
    from app.requirements.matching_tools import TARGETED_SELECTION_PROMPT
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "search")
    class Client:
        def complete_tool_selection(self, **kw):
            packet = json.loads(kw["user_prompt"])
            assert packet["more_candidate_claim_ids"] == [case["claim_id"]]
            assert case["atom_id"] not in [row["atom_id"] for row in packet["candidates"]]
            assert TARGETED_SELECTION_PROMPT in kw["system_prompt"]
            return {"content": json.dumps({"relation": "no_link", "atom_id": None, "quote": ""})}
    assert not run_case(case, Client())["task_success"]
