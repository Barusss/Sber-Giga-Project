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
        def complete_json(self, **kw):
            return {"relation": "no_link", "atom_id": None, "quote": ""}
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
        def complete_json(self, **kw):
            return {"relation": "supports", "atom_id": case["atom_id"], "quote": literal}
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
            assert TARGETED_SELECTION_PROMPT == kw["system_prompt"]
            return {"content": json.dumps({"relation": "no_link", "atom_id": None, "quote": ""})}
        def complete_json(self, **kw):
            return {"relation": "no_link", "atom_id": None, "quote": ""}
    assert not run_case(case, Client())["task_success"]


def test_finalization_uses_disclosed_source_not_stale_preview():
    from app.requirements.matching_tools import TARGETED_FINAL_PROMPT
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "context")
    _, packet, literal = fixture(case)
    class Client:
        def complete_tool_selection(self, **kw):
            return {"tool_calls": [{"id": "1", "type": "function", "function": {
                "name": "get_candidate_context",
                "arguments": json.dumps({"claim_id": case["claim_id"], "atom_id": case["atom_id"]})
            }}]}
        def complete_json(self, **kw):
            assert TARGETED_FINAL_PROMPT in kw["system_prompt"]
            final = json.loads(kw["user_prompt"])
            row = next(r for r in final["candidates"] if r["atom_id"] == case["atom_id"])
            assert row["text"] == literal and row["text_kind"] == "source"
            assert all("correct" not in r and "success" not in r for r in final["tool_results"])
            return {"relation": case["expected_relation"], "atom_id": case["atom_id"], "quote": literal}
    assert run_case(case, Client())["task_success"]


def test_irrelevant_native_context_triggers_bounded_search_not_hidden_injection():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "search")
    class Client:
        def complete_tool_selection(self, **kw):
            visible = json.loads(kw["user_prompt"])["candidates"][0]["atom_id"]
            return {"tool_calls": [{"id": "1", "type": "function", "function": {
                "name": "get_candidate_context",
                "arguments": json.dumps({"claim_id": case["claim_id"], "atom_id": visible})
            }}]}
        def complete_json(self, **kw):
            final = json.loads(kw["user_prompt"])
            assert case["atom_id"] in [r["atom_id"] for r in final["candidates"]]
            assert any(r["name"] == "search_claim_evidence" for r in final["tool_results"])
            return {"relation": "no_link", "atom_id": None, "quote": ""}
    result = run_case(case, Client())
    assert result["error"] is None
    assert not result["task_success"]
    assert result["tool_calling"]["orchestrator_calls"] == 1


def test_missing_context_is_recovered_without_crediting_model_tool_call():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "context")
    _, _, literal = fixture(case)
    class Client:
        def complete_tool_selection(self, **kw):
            return {"content": '{"no_tools":true}'}
        def complete_json(self, **kw):
            packet = json.loads(kw["user_prompt"])
            assert any(r["atom_id"] == case["atom_id"] and r["text"] == literal
                       and r["text_kind"] == "source" for r in packet["candidates"])
            return {"relation": "supports", "atom_id": case["atom_id"], "quote": literal}
    result = run_case(case, Client())
    assert result["task_success"] and not result["strict_task_success"]
    assert result["tool_calling"]["requested_calls"] == 0
    assert result["tool_calling"]["orchestrator_matching_calls"] == 1
    assert result["tool_reports"][0]["origin"] == "orchestrator"


def test_clear_answer_does_not_trigger_automatic_tools():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "no_tool")
    _, _, literal = fixture(case)
    class Client:
        def complete_tool_selection(self, **kw):
            return {"content": '{"no_tools":true}'}
        def complete_json(self, **kw):
            assert not json.loads(kw["user_prompt"])["tool_results"]
            return {"relation": "supports", "atom_id": case["atom_id"], "quote": literal}
    result = run_case(case, Client())
    assert result["task_success"] and result["strict_task_success"]
    assert not result["tool_calling"]["orchestrator_calls"]


def test_numeric_gap_after_native_context_still_runs_verifier():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "numeric")
    class Client:
        def complete_tool_selection(self, **kw):
            return {"tool_calls": [{"id": "1", "type": "function", "function": {
                "name": "get_candidate_context",
                "arguments": json.dumps({"claim_id": case["claim_id"], "atom_id": case["atom_id"]})
            }}]}
        def complete_json(self, **kw):
            results = json.loads(kw["user_prompt"])["tool_results"]
            verified = next(r["result"]["analysis"] for r in results if r["name"] == "verify_params")
            assert verified["comparison_status"] == "unknown"
            return {"relation": "needs_review", "atom_id": None, "quote": ""}
    result = run_case(case, Client())
    assert result["task_success"]
    assert result["tool_calling"]["orchestrator_matching_calls"] == 1
    assert result["tool_calling"]["successful_matching_calls"] == 1


def test_redundant_native_reads_are_not_executed_or_credited():
    case = next(c for c in json.loads(DATASET.read_text())["cases"] if c["category"] == "no_tool")
    _, packet, literal = fixture(case)
    class Client:
        def complete_tool_selection(self, **kw):
            return {"tool_calls": [{"id": str(i), "type": "function", "function": {
                "name": "get_candidate_context",
                "arguments": json.dumps({"claim_id": case["claim_id"], "atom_id": row["atom_id"]})
            }} for i, row in enumerate(packet["candidates"])]}
        def complete_json(self, **kw):
            assert not json.loads(kw["user_prompt"])["tool_results"]
            return {"relation": "supports", "atom_id": case["atom_id"], "quote": literal}
    result = run_case(case, Client())
    assert result["task_success"] and not result["strict_task_success"]
    stats = result["tool_calling"]
    assert stats["requested_calls"] == stats["native_skipped_calls"] == 2
    assert stats["executed_calls"] == stats["successful_matching_calls"] == stats["orchestrator_calls"] == 0
    assert {r["reason"] for r in result["tool_reports"]} == {"identical_visible_source", "empty_administrative_note"}
