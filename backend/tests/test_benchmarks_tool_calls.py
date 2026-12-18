"""Offline validation and comparison of native tool calls."""
import pytest

from app.benchmarks.tool_calls import MAX_TOOL_CALLS, ToolCallBatch, validate_tool_calls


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
