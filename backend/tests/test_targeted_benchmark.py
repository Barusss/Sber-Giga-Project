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
