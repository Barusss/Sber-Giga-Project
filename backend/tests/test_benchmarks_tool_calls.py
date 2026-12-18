"""Offline validation and comparison of native tool calls."""
import json

import pytest

from app.benchmarks.replay import reconstruct_packet
from app.benchmarks.schema import ExpectedToolCall
from app.benchmarks.tool_calls import (
    MAX_TOOL_CALLS,
    ToolCallBatch,
    execute_tool_calls,
    normalize_expected_call,
    normalize_tool_arguments,
    normalize_tool_call,
    validate_tool_calls,
)
from benchmark_fixtures import make_payload


def function_call(call_id="call_1", name="get_candidate_context", arguments='{"atom_id":"i1","requirement_ids":["i2"]}'):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def test_validate_tool_calls_absent_or_none():
    for raw in ({}, {"tool_calls": None}):
        batch = validate_tool_calls(raw.get("tool_calls"))
        assert batch == ToolCallBatch(requested=0, valid_calls=[], valid_count=0, error=None)


def test_validate_tool_calls_rejects_non_list():
    batch = validate_tool_calls("bad")
    assert batch.requested == 0
    assert batch.valid_calls == []
    assert batch.valid_count == 0
    assert batch.error == "tool_calls_not_list"


def test_validate_tool_calls_rejects_too_many_calls():
    calls = [function_call(f"call_{index}") for index in range(MAX_TOOL_CALLS + 1)]
    batch = validate_tool_calls(calls)
    assert batch.requested == MAX_TOOL_CALLS + 1
    assert batch.valid_calls == []
    assert batch.valid_count == 0
    assert batch.error == "too_many_tool_calls"


@pytest.mark.parametrize("bad_call", [
    "not-a-dict",
    {"id": "call_1", "type": "other", "function": {"name": "verify_params", "arguments": "{}"}},
    {"id": "", "type": "function", "function": {"name": "verify_params", "arguments": "{}"}},
    {"id": 5, "type": "function", "function": {"name": "verify_params", "arguments": "{}"}},
    {"type": "function", "function": {"name": "verify_params", "arguments": "{}"}},
    {"id": "call_1", "type": "function", "function": "bad"},
    {"id": "call_1", "type": "function", "function": None},
])
def test_validate_tool_calls_rejects_any_invalid_wrapper(bad_call):
    batch = validate_tool_calls([function_call("call_ok"), bad_call])
    assert batch.requested == 2
    assert batch.valid_calls == []
    assert batch.valid_count == 0
    assert batch.error == "invalid_tool_call_wrapper"


def test_validate_tool_calls_rejects_duplicate_ids():
    batch = validate_tool_calls([function_call("call_1"), function_call("call_1")])
    assert batch.requested == 2
    assert batch.valid_calls == []
    assert batch.valid_count == 0
    assert batch.error == "invalid_tool_call_wrapper"


def test_validate_tool_calls_accepts_valid_wrappers_without_checking_function_payload():
    calls = [
        function_call("call_1", name="get_candidate_context", arguments="{}"),
        {
            "id": "call_2",
            "type": "function",
            # Name/arguments validation belongs to MatchingTools.execute.
            "function": {"name": None, "arguments": "not-json"},
        },
    ]
    batch = validate_tool_calls(calls)
    assert batch.requested == 2
    assert batch.valid_calls == calls
    assert batch.valid_count == 2
    assert batch.error is None


def local_ids(payload):
    packet = reconstruct_packet(payload)
    return packet.ids


def local_call(name, *, call_id="call_1", arguments=None, payload=None):
    ids = local_ids(payload or make_payload())
    args = arguments
    if args is None:
        args = {"atom_id": ids.forward["znp-1"], "requirement_ids": [ids.forward["tu-1"]]}
    return function_call(call_id, name=name, arguments=json.dumps(args))


def test_execute_tool_calls_reports_context_and_verify_params():
    payload = make_payload()
    packet = reconstruct_packet(payload)
    calls = [
        local_call("get_candidate_context", call_id="call_1", payload=payload),
        local_call("verify_params", call_id="call_2", payload=payload),
    ]
    reports = execute_tool_calls(packet.tools, calls)
    assert [report["tool"] for report in reports] == ["get_candidate_context", "verify_params"]
    assert [report["success"] for report in reports] == [True, True]
    assert reports[0]["atom_id"] == packet.ids.forward["znp-1"]
    assert reports[0]["requirement_ids"] == [packet.ids.forward["tu-1"]]
    assert reports[1]["atom_id"] == packet.ids.forward["znp-1"]


def test_execute_tool_calls_reports_tool_errors_in_call_order():
    payload = make_payload()
    packet = reconstruct_packet(payload)
    calls = [
        local_call("unknown_tool", call_id="call_1", payload=payload),
        function_call("call_2", name="verify_params", arguments="not-json"),
        local_call(
            "get_candidate_context",
            call_id="call_3",
            arguments={"atom_id": "missing", "requirement_ids": [packet.ids.forward["tu-1"]]},
            payload=payload,
        ),
        local_call(
            "verify_params",
            call_id="call_4",
            arguments={"atom_id": packet.ids.forward["znp-1"], "requirement_ids": [packet.ids.forward["tu-2"]]},
            payload=payload,
        ),
    ]
    reports = execute_tool_calls(packet.tools, calls)
    assert [(report["tool"], report["success"]) for report in reports] == [
        ("unknown_tool", False),
        ("verify_params", False),
        ("get_candidate_context", False),
        ("verify_params", False),
    ]
    assert [report.get("error") for report in reports] == [
        "unknown_tool",
        "invalid_json_arguments",
        "unknown_atom",
        "candidate_outside_atom_scope",
    ]


def test_normalize_tool_arguments_ignores_key_and_requirement_order():
    first = normalize_tool_arguments({
        "requirement_ids": ["R2", "R1"],
        "atom_id": "A1",
        "nested": {"b": 2, "a": 1},
    })
    second = normalize_tool_arguments({
        "nested": {"a": 1, "b": 2},
        "atom_id": "A1",
        "requirement_ids": ["R1", "R2"],
    })
    assert first == second
    assert first["requirement_ids"] == ["R1", "R2"]


def test_normalize_tool_call_maps_actual_local_aliases():
    assert normalize_tool_call(
        "verify_params",
        '{"atom_id":"i1","requirement_ids":["i3","i2"]}',
        id_map={"i1": "A1", "i2": "R1", "i3": "R2"},
    ) == normalize_tool_call(
        "verify_params",
        {"atom_id": "A1", "requirement_ids": ["R1", "R2"]},
    )


def test_normalize_tool_call_keeps_unknown_local_alias_and_rejects_invalid_args():
    mapped = normalize_tool_call(
        "verify_params",
        {"atom_id": "i99", "requirement_ids": ["i1"]},
        id_map={"i1": "R1"},
    )
    expected = normalize_expected_call(ExpectedToolCall(
        name="verify_params",
        arguments={"atom_id": "i99", "requirement_ids": ["R1"]},
    ))
    assert mapped == expected
    assert normalize_tool_call("verify_params", "not-json") is None
    assert normalize_tool_call("verify_params", "[]") is None
    assert normalize_tool_call("verify_params", None) is None
    assert normalize_tool_call("verify_params", {"atom_id": "A1"}) != normalize_tool_call(
        "verify_params",
        {"atom_id": "A1", "requirement_ids": []},
    )


def test_normalize_tool_call_requires_dict_arguments():
    with pytest.raises(ValueError):
        normalize_tool_arguments(["not-a-dict"])
