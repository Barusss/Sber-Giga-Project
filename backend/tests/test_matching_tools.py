"""Native tool dispatch and bounded two-turn benchmark, entirely offline."""
import json

import httpx
import pytest

from app.ai.deepseek import DeepSeekAPIError, DeepSeekClient, DeepSeekResponseError
from app.core.config import Settings
from app.requirements.compact_payload import compact_request
from app.requirements.grouped_matching import CONFLICT_FIRST_PROMPT, CONDITION_PROMPT, prepare_group_request
from app.requirements.matching_tools import MATCHING_TOOLS, MatchingTools
from scripts.benchmark_matching_tools import (
    BoundedHTTP, RESULTS_SEPARATOR, SELECTION_PROMPT, load_saved_first_round,
    prompt_messages, run_tool_round, tool_metrics, wire,
)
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
    assert "source_pool" not in context
    assert "source_pool" in context["note"]
    # Every reference still resolves to its exact full source in the initial
    # compact request. Context is not removed or converted into quote permission.
    for row in [context["znp"], *context["tu"]]:
        for key in ("source_ids", "context_source_ids", "point_source_ids"):
            for sid in row.get(key, []):
                assert tools.text(tools.sources[sid]) == packet["payload"]["text_pool"][
                    packet["payload"]["source_pool"][sid]["text_id"]]
    assert tools.text(tools.sources["s4"]) == "Контекст пункта"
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


def test_native_selection_then_independent_json_final(packet):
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
        if len(requests) == 1:
            assert body["tools"] == MATCHING_TOOLS
            assert body["tool_choice"] == "auto"
            assert SELECTION_PROMPT in body["messages"][0]["content"]
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "reasoning_content": "test-provider-state",
                "tool_calls": [{"id": f"call-{i}", "type": "function",
                                "function": {"name": name, "arguments": tool_args(packet)}}
                               for i, name in enumerate(("get_candidate_context", "verify_params"))],
            }}], "usage": {"total_tokens": 10}})
        assert "tools" not in body and "tool_choice" not in body
        assert body["response_format"] == {"type": "json_object"}
        assert [m["role"] for m in body["messages"]] == ["system", "user"]
        assert "test-provider-state" not in wire(body)
        original, extra = body["messages"][1]["content"].split(RESULTS_SEPARATOR, 1)
        assert original == packet["encoded"]
        outputs = json.loads(extra)
        assert [row["call_id"] for row in outputs] == ["call-0", "call-1"]
        assert [row["name"] for row in outputs] == ["get_candidate_context", "verify_params"]
        assert outputs[0]["result"]["znp"]["text"] == packet["payload"]["text_pool"]["t2"]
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
    assert trace["messages"][2]["reasoning_content"] == "test-provider-state"
    assert trace["final_request_messages"] == requests[1]["messages"]
    _, extra = requests[1]["messages"][1]["content"].split(RESULTS_SEPARATOR, 1)
    assert [row["result"] for row in json.loads(extra)] == [
        json.loads(m["content"]) for m in trace["messages"][3:]]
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


def test_parent_source_pool_never_retransmitted(packet):
    payload = packet["payload"]
    parent = payload["tu_candidates"]["tu-1"]
    for i in range(300):
        tid, sid = f"extra-text-{i}", f"extra-source-{i}"
        payload["text_pool"][tid] = "Полный родительский контекст " * 50 + str(i)
        payload["source_pool"][sid] = {"text_id": tid}
        parent["point_source_ids"].append(sid)
    encoded, aliases = compact_request(payload, records=True)
    tools = MatchingTools(json.loads(encoded))
    args = json.dumps({"atom_id": aliases.forward["znp-1"],
                       "requirement_ids": [aliases.forward["tu-1"]]})
    outputs = [tools.execute("get_candidate_context", args) for _ in range(2)]
    assert all(report["success"] for _, report in outputs)
    assert sum(len(wire(output).encode("utf-8")) for output, _ in outputs) < 100_000
    for output, _ in outputs:
        assert output["tu"][0]["point_source_ids"] == parent["point_source_ids"]
        assert "Полный родительский контекст" not in wire(output)
        assert tools.text(tools.sources["extra-source-299"]).endswith("299")


@pytest.mark.parametrize("decision", ["irrelevant", "unread_link", "tool"])
def test_native_matching_defers_large_point_context_without_losing_evidence(packet, decision):
    from app.requirements.matching_tools import (
        complete_matching, expand_records, POINT_PREVIEW_PROMPT,
    )
    payload = packet["payload"]
    text = "Дополнительное исходное положение " * 300
    payload["text_pool"]["deferred-text"] = text
    payload["source_pool"]["deferred-source"] = {"text_id": "deferred-text"}
    payload["tu_candidates"]["tu-1"]["point_source_ids"].append("deferred-source")
    # A range and explicit context remain in the initial request even if
    # also listed as part of the full point.
    payload["tu_candidates"]["tu-1"]["context_source_ids"] = ["s4"]
    payload["evidence_ranges"] = {"e1": ["s1", 0, 5]}
    payload["tu_candidates"]["tu-1"]["range_ids"] = ["e1"]
    encoded, aliases = compact_request(payload, records=True)
    rid, aid = aliases.forward["tu-1"], aliases.forward["znp-1"]
    calls = []

    class Model:
        config = Settings(_env_file=None, requirements_grouped_context_tokens=512000)

        def complete_tool_selection(self, *, system_prompt, user_prompt, tools):
            calls.append("selection")
            assert POINT_PREVIEW_PROMPT in system_prompt
            data = expand_records(json.loads(user_prompt))
            c = data["tu_candidates"][rid]
            assert c["point_context_deferred"] is True
            assert c["source_ids"] == ["s1"]
            assert c["context_source_ids"] == ["s4"]
            assert c["range_ids"] == ["e1"]
            assert data["evidence_ranges"] == payload["evidence_ranges"]
            assert "deferred-source" not in data["source_pool"]
            assert "deferred-text" not in data["text_pool"]
            if decision == "tool":
                return {"tool_calls": [{"id": "one", "type": "function",
                        "function": {"name": "get_candidate_context",
                                     "arguments": json.dumps({"atom_id": aid, "requirement_ids": [rid]})}}]}
            links = [{"requirement_id": rid, "relation": "supports"}] if decision == "unread_link" else []
            return {"content": json.dumps({"links": [{"atom_id": aid, "links": links}]})}

        def complete_json(self, *, system_prompt, user_prompt):
            calls.append("final")
            data = expand_records(json.loads(user_prompt))
            assert data["text_pool"]["deferred-text"] == text
            assert data["source_pool"]["deferred-source"] == {"text_id": "deferred-text"}
            assert data["tu_candidates"][rid]["source_ids"] == ["s1"]
            if decision == "tool":
                result = data["tool_results"][0]["result"]["tu"][0]
                assert "deferred-source" in result["point_source_ids"]
            return {"links": []}

    complete_matching(Model(), packet["prompt"], encoded)
    assert calls == (["selection"] if decision == "irrelevant" else ["selection", "final"])


def test_selective_matching_skips_selector_for_clear_pair_with_full_context(packet):
    from app.requirements.matching_tools import complete_matching
    payload = packet["payload"]
    payload["text_pool"]["t1"] = payload["text_pool"]["t2"] = "Частота 50 Гц."
    encoded, _ = compact_request(payload, records=True)
    calls = []

    class Model:
        config = Settings(_env_file=None, requirements_grouped_context_tokens=512000)

        def complete_tool_selection(self, **kwargs):
            pytest.fail("No paid selector is necessary for the clear pair")

        def complete_json(self, *, system_prompt, user_prompt):
            calls.append(user_prompt)
            return {"links": []}

    assert complete_matching(Model(), packet["prompt"], encoded, selective=True) == {"links": []}
    assert calls == [encoded]


def test_selective_matching_retains_native_round_for_ambiguous_numeric_scope(packet):
    from app.requirements.matching_tools import complete_matching, matching_tool_need
    payload = packet["payload"]
    payload["text_pool"]["t1"] = "Давление газа 4,2 МПа."
    payload["text_pool"]["t2"] = "Давление 4,2 МПа."
    encoded, _ = compact_request(payload, records=True)
    assert matching_tool_need(json.loads(encoded)) == "ambiguous_numeric_pair"
    calls = []

    class Model:
        config = Settings(_env_file=None, requirements_grouped_context_tokens=512000)

        def complete_tool_selection(self, **kwargs):
            calls.append("selection")
            return {"content": '{"links":[]}'}

        def complete_json(self, **kwargs):
            pytest.fail("An explicit native selection with a direct verdict needs no second call")

    assert complete_matching(Model(), packet["prompt"], encoded, selective=True) == {"links": []}
    assert calls == ["selection"]


def test_saved_first_round_dry_run_and_continuation_use_no_extra_initial_call(packet, tmp_path):
    plan = {"request_sha256": "same", "model": "deepseek-flash", "thinking": "disabled",
            "clause": "10.5", "atoms": 2, "initial_bytes": 1000}
    first = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call-original", "type": "function",
         "function": {"name": "get_candidate_context", "arguments": tool_args(packet)}}]}
    response = {"status": 200, "body": {"choices": [{"finish_reason": "tool_calls", "message": first}],
                                       "usage": {"total_tokens": 20}}}
    for name, value in {
        "plan.json": plan,
        "summary.json": {"http_attempts": 1, "error":
                         "Tool outputs exceed benchmark byte budget; no follow-up sent."},
        "provider_responses.json": [response],
    }.items():
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    saved, message = load_saved_first_round(tmp_path, plan)
    assert saved == response and message == first
    with pytest.raises(ValueError, match="differs"):
        load_saved_first_round(tmp_path, {**plan, "request_sha256": "different"})
    offline = {}
    assert run_tool_round(packet, None, context_bytes=512000, trace=offline,
                          first_message=message, dry_run=True, legacy_selection=True) is None
    assert 0 < offline["tool_bytes"] < 100000
    assert offline["followup_input_bytes"] > offline["tool_bytes"]
    calls = []
    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert "tools" not in body and "tool_choice" not in body
        assert body["response_format"] == {"type": "json_object"}
        assert body["messages"] == offline["final_request_messages"]
        original, extra = body["messages"][1]["content"].split(RESULTS_SEPARATOR, 1)
        assert original == packet["encoded"]
        assert json.loads(extra)[0]["call_id"] == "call-original"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": '{"links":[]}'}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BoundedHTTP(http, max_attempts=1)
        cfg = Settings(_env_file=None, deepseek_api_key="test-key")
        result = run_tool_round(packet, DeepSeekClient(config=cfg, http_client=bounded),
                                context_bytes=512000, first_message=message, legacy_selection=True)
        assert result == {"links": []}
        assert bounded.attempts == len(calls) == 1
        with pytest.raises(DeepSeekAPIError, match="budget exhausted"):
            bounded.post("https://example.test")
    (tmp_path / "summary.json").write_text(json.dumps({"http_attempts": 2}), encoding="utf-8")
    with pytest.raises(ValueError, match="Not a verified"):
        load_saved_first_round(tmp_path, plan)


def test_legacy_selection_prompt_is_preserved_for_saved_request(packet):
    from app.requirements.matching_tools import TOOL_PROMPT
    legacy = prompt_messages(packet, legacy_selection=True)
    current = prompt_messages(packet)
    assert legacy == [
        {"role": "system", "content": packet["prompt"] + TOOL_PROMPT
         + "\nИтоговый ответ должен быть одним JSON-объектом без Markdown."},
        {"role": "user", "content": packet["encoded"]},
    ]
    assert current[1] == legacy[1]
    assert current[0]["content"] == legacy[0]["content"] + SELECTION_PROMPT


@pytest.mark.parametrize("content,expected", [
    ('<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="get_candidate_context">', "textual tool markup"),
    ("   ", "empty content"),
    ("not json", "not JSON"),
    ("[]", "not a JSON object"),
])
def test_final_invalid_response_never_retried_or_executed(packet, content, expected):
    first = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call-original", "type": "function",
         "function": {"name": "get_candidate_context", "arguments": tool_args(packet)}}]}
    trace = {}
    def handler(request):
        body = json.loads(request.content)
        assert "tools" not in body and "tool_choice" not in body
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": content}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BoundedHTTP(http, max_attempts=1)
        cfg = Settings(_env_file=None, deepseek_api_key="test-key")
        with pytest.raises(DeepSeekResponseError, match=expected):
            run_tool_round(packet, DeepSeekClient(config=cfg, http_client=bounded),
                           context_bytes=512000, first_message=first, trace=trace)
        assert bounded.attempts == 1
    assert trace["requested_tool_calls"] == len(trace["tool_reports"]) == 1


def test_final_context_guard_stops_before_http(packet):
    first = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call-original", "type": "function",
         "function": {"name": "get_candidate_context", "arguments": tool_args(packet)}}]}
    trace = {}
    run_tool_round(packet, None, context_bytes=512000, first_message=first, trace=trace, dry_run=True)
    with pytest.raises(DeepSeekResponseError, match="context budget"):
        # No client is passed: reaching the HTTP call would fail the test.
        run_tool_round(packet, None, context_bytes=trace["followup_input_bytes"] + 6255,
                       first_message=first)


def test_textual_tool_markup_in_first_response_is_not_executed(packet):
    class Model:
        def complete_tool_turn(self, **kwargs):
            return {"role": "assistant", "content": '<｜｜DSML｜｜ calls>'}
    trace = {}
    with pytest.raises(DeepSeekResponseError, match="textual tool markup"):
        run_tool_round(packet, Model(), context_bytes=512000, trace=trace)
    assert trace["requested_tool_calls"] == 0
    assert trace["tool_reports"] == []


def test_numeric_tool_output_is_stable_across_python_hash_seeds():
    import os
    import subprocess
    import sys

    script = """
import json
from app.requirements.tools import tool_verify_engineering_params
result = tool_verify_engineering_params(
    "Напряжение 10 кВ, 35 кВ, 110 кВ; мощность 20 МВт и 30 МВт; I категория, II категория.",
    "Напряжение 6 кВ, 20 кВ; мощность 40 МВт и 50 МВт; III категория.",
)
print(json.dumps(result, ensure_ascii=False, sort_keys=True))
"""
    outputs = [subprocess.check_output(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONHASHSEED": str(seed)},
    ) for seed in (1, 2, 3)]
    assert outputs[0] == outputs[1] == outputs[2]
    result = json.loads(outputs[0])
    assert len(result["extracted"]["tu"]["voltage"]) == 3
    assert result["comparison_status"] != "match"
