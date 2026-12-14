"""Native tool dispatch and bounded two-turn benchmark, entirely offline."""
import json

import httpx
import pytest

from app.ai.deepseek import DeepSeekAPIError, DeepSeekClient, DeepSeekResponseError
from app.core.config import Settings
from app.requirements.compact_payload import compact_request
from app.requirements.grouped_matching import CONFLICT_FIRST_PROMPT, CONDITION_PROMPT, prepare_group_request
from app.requirements.matching_tools import MATCHING_TOOLS, MatchingTools
from scripts.benchmark_matching_tools import BoundedHTTP, run_tool_round, tool_metrics
from scripts.smoke_one_compact_group import prepare_packet, summarize
from test_znp_first import atom


@pytest.fixture
def packet():
    tu = "частота 50 ± 0,8 Гц; АРВ сильного действия"
    znp = "частота 55 Гц; АРВ слабого действия"
    data = {"phase": "matching",
            "text_pool": {"t1": tu, "t2": znp, "t3": "Другая установка", "t4": "Контекст пункта"},
            "source_pool": {"s1": {"text_id": "t1"}, "s2": {"text_id": "t2"},
                            "s3": {"text_id": "t3"}, "s4": {"text_id": "t4"}},
            "tu_candidates": {
                "tu-1": {"clause_number": "2.4.3", "text_id": "t1",
                         "source_ids": ["s1"], "point_source_ids": ["s1", "s4"]},
                "tu-2": {"clause_number": "3.1", "text_id": "t3",
                         "source_ids": ["s3"], "point_source_ids": ["s3"]}},
            "znp_atoms": [
                {"id": "znp-1", "clause_number": "10.5", "text_id": "t2", "source_ids": ["s2"],
                 "candidate_ids": ["tu-1"], "context_candidate_ids": []},
                {"id": "znp-2", "clause_number": "10.6", "text_id": "t3", "source_ids": ["s3"],
                 "candidate_ids": ["tu-2"], "context_candidate_ids": []},
            ]}
    p = prepare_packet(data, "10.5", 220000, focused=True)
    assert p is not None
    return p


def tool_args(packet, *, rid="tu-1"):
    ids = packet["ids"].forward
    return json.dumps({"atom_id": ids["znp-1"], "requirement_ids": [ids[rid]]})


def test_tools_return_original_context_and_existing_numeric_analysis(packet):
    assert CONFLICT_FIRST_PROMPT in packet["prompt"]
    assert CONDITION_PROMPT not in packet["prompt"]
    assert "review_parts" not in packet["payload"]["znp_atoms"][0]
    tools = MatchingTools(json.loads(packet["encoded"]))
    context, report = tools.execute("get_candidate_context", tool_args(packet))
    assert report["success"]
    assert context["znp"]["text"] == packet["payload"]["text_pool"]["t2"]
    assert context["tu"][0]["text"] == packet["payload"]["text_pool"]["t1"]
    assert context["tu"][0]["source_ids"] == ["s1"]
    assert context["tu"][0]["point_source_ids"] == ["s1", "s4"]
    assert context["source_pool"]["s4"]["text"] == "Контекст пункта"
    assert set(context["source_pool"]) == {"s1", "s2", "s4"}
    result, report = tools.execute("verify_params", tool_args(packet))
    assert report["success"]
    analysis = result["comparisons"][0]["analysis"]
    assert any(q["value"] == "55" and q["unit"] == "гц" for q in analysis["extracted"]["znp"]["quantities"])
    assert "не доказывает соответствие" in result["note"]


@pytest.mark.parametrize("name,args,expected", [
    ("unknown", "{}", "unknown_tool"),
    ("verify_params", "{", "invalid_json_arguments"),
    ("verify_params", "{}", "invalid_arguments"),
    ("get_candidate_context", '{"atom_id":"nonexistent","requirement_ids":["bad"]}', "unknown_atom"),
])
def test_invalid_calls_are_reported_not_executed(packet, name, args, expected):
    tools = MatchingTools(json.loads(packet["encoded"]))
    output, report = tools.execute(name, args)
    assert not report["success"]
    assert output["error"] == expected


def test_cannot_read_other_atoms_candidate(packet):
    tools = MatchingTools(json.loads(packet["encoded"]))
    output, report = tools.execute("get_candidate_context", tool_args(packet, rid="tu-2"))
    assert not report["success"]
    assert output == {"error": "candidate_outside_atom_scope"}


def test_native_two_turns_return_tool_result_and_preserve_reasoning(packet):
    requests = []
    ids = packet["ids"].forward
    answer = {"links": [
        {"atom_id": ids["znp-1"], "role": "technical", "role_reason": "Проверено", "search_more": False,
         "links": [{"requirement_id": ids["tu-1"], "relation": "conflicts",
                    "tu_quote": packet["payload"]["text_pool"]["t1"],
                    "znp_quote": packet["payload"]["text_pool"]["t2"], "reasoning": "Различаются"}]},
        {"atom_id": ids["znp-2"], "role": "technical", "role_reason": "Проверено",
         "search_more": False, "links": []}]}

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["tools"] == MATCHING_TOOLS
        if len(requests) == 1:
            assert body["tool_choice"] == "auto"
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "reasoning_content": "test-provider-state",
                "tool_calls": [{"id": f"call-{i}", "type": "function",
                                "function": {"name": name, "arguments": tool_args(packet)}}
                               for i, name in enumerate(("get_candidate_context", "verify_params"))],
            }}], "usage": {"total_tokens": 10}})
        assert body["tool_choice"] == "none"
        assert body["messages"][2]["reasoning_content"] == "test-provider-state"
        assert [m["tool_call_id"] for m in body["messages"][3:]] == ["call-0", "call-1"]
        assert json.loads(body["messages"][3]["content"])["znp"]["text"] == packet["payload"]["text_pool"]["t2"]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(answer), "reasoning_content": "state-2",
        }}], "usage": {"total_tokens": 20}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BoundedHTTP(http)
        cfg = Settings(_env_file=None, deepseek_api_key="test-key", deepseek_thinking="enabled")
        trace = {}
        decoded = run_tool_round(packet, DeepSeekClient(config=cfg, http_client=bounded),
                                 context_bytes=512000, trace=trace)
        assert bounded.attempts == 2
        with pytest.raises(DeepSeekAPIError, match="budget exhausted"):
            bounded.post("https://example.test")
        assert len(requests) == 2
    assert summarize(packet, decoded)["semantic_controls_pass"]
    metrics = tool_metrics(packet, trace)
    assert metrics["requested"] == metrics["executed"] == metrics["successful"] == 2
    assert metrics["focus_ranked_candidates_inspected"] == [{"rank": 1, "clause": "2.4.3"}]


def test_no_tools_selected_is_not_reported_as_success(packet):
    class Model:
        calls = 0
        def complete_tool_turn(self, **kwargs):
            self.calls += 1
            return {"role": "assistant", "content": '{"links":[]}'}
    model = Model()
    trace = {}
    assert run_tool_round(packet, model, context_bytes=512000, trace=trace) == {"links": []}
    assert model.calls == 1
    assert tool_metrics(packet, trace)["successful"] == 0


def test_legacy_and_focused_prompts_have_distinct_fingerprints_and_same_payload():
    rows = [(atom(1, "Мощность 150 кВт; частота 50 Гц"), [], [])]
    old = prepare_group_request(rows, compact_format=True)
    new = prepare_group_request(rows, compact_format=True, conflict_first=True)
    assert old[1] == new[1]
    assert old[0] != new[0]
    assert CONFLICT_FIRST_PROMPT in new[0]
