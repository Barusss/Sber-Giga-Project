"""Offline benchmark replay and synthetic fixture tests."""
import json

import pytest

import socket

from app.benchmarks import replay
from app.benchmarks.replay import ReplayError, parse_final_answer, reconstruct_packet, replay_case
from app.benchmarks.schema import BenchmarkCase, ExpectedResult, parse_dataset
from app.requirements.compact_payload import compact_request
from app.requirements.matching_tools import MatchingTools, expand_records
from benchmark_fixtures import make_answer_content, make_case, make_dataset, make_payload


def test_synthetic_payload_roundtrips_and_initializes_tools():
    payload = make_payload()
    encoded, ids = compact_request(payload, records=True)
    tools = MatchingTools(json.loads(encoded))
    assert ids.decode(expand_records(json.loads(encoded))) == payload
    assert len(tools.atoms) == len(payload["znp_atoms"])
    assert tools.atoms[ids.forward["znp-1"]]["clause_number"] == "10.5"
    assert tools.requirements[ids.forward["tu-1"]]["clause_number"] == "2.4.3"


def test_reconstruct_packet_returns_encoded_ids_and_tools():
    payload = make_payload()
    packet = reconstruct_packet(payload)
    expected_encoded, expected_ids = compact_request(payload, records=True)
    assert packet.encoded == expected_encoded
    assert packet.ids.forward == expected_ids.forward
    assert isinstance(packet.tools, MatchingTools)
    assert set(packet.tools.atoms) == {
        packet.ids.forward[atom["id"]] for atom in payload["znp_atoms"]
    }


def test_reconstruct_packet_rejects_roundtrip_mismatch(monkeypatch):
    class BadIds:
        def decode(self, value):
            return {}

    monkeypatch.setattr(replay, "compact_request", lambda payload, records=True: ("{}", BadIds()))
    with pytest.raises(ReplayError) as exc:
        reconstruct_packet(make_payload())
    assert "packet_roundtrip_mismatch" in str(exc.value)


def test_parse_final_answer_handles_single_and_two_turn_responses():
    payload = make_payload()
    ids = reconstruct_packet(payload).ids
    content = json.dumps({"links": []})

    single, error = parse_final_answer([{"role": "assistant", "content": content}], ids)
    assert error is None
    assert single == {"links": []}

    two, error = parse_final_answer([
        {"role": "assistant", "content": None, "tool_calls": []},
        {"role": "assistant", "content": content},
    ], ids)
    assert error is None
    assert two == {"links": []}


def test_parse_final_answer_rejects_missing_or_invalid_content():
    ids = reconstruct_packet(make_payload()).ids
    assert parse_final_answer([{"role": "assistant", "content": None}], ids) == (
        None,
        "missing_final_content",
    )
    assert parse_final_answer([{"role": "assistant", "content": 5}], ids) == (
        None,
        "missing_final_content",
    )
    assert parse_final_answer([{"role": "assistant", "content": "{bad"}], ids) == (
        None,
        "invalid_final_json",
    )
    assert parse_final_answer([{"role": "assistant", "content": "[]"}], ids) == (
        None,
        "final_not_object",
    )


def test_parse_final_answer_decodes_local_aliases():
    payload = make_payload()
    ids = reconstruct_packet(payload).ids
    local_atom = ids.forward["znp-1"]
    local_requirement = ids.forward["tu-1"]
    content = json.dumps({
        "links": [{
            "atom_id": local_atom,
            "requirement_id": local_requirement,
            "relation": "supports",
        }],
    })
    decoded, error = parse_final_answer([{"role": "assistant", "content": content}], ids)
    assert error is None
    assert decoded["links"][0]["atom_id"] == "znp-1"
    assert decoded["links"][0]["requirement_id"] == "tu-1"


def build_case(**overrides):
    return parse_dataset(make_dataset(make_case(**overrides))).cases[0]


def local_content(payload, *, answer=None):
    import json

    packet = reconstruct_packet(payload)
    decoded = answer if answer is not None else json.loads(make_answer_content(payload))
    return json.dumps(packet.ids.encode(decoded), ensure_ascii=False)


def local_tool_call(payload, call_id="call_1", name="get_candidate_context", *, args=None):
    import json

    packet = reconstruct_packet(payload)
    arguments = args or {
        "atom_id": packet.ids.forward["znp-1"],
        "requirement_ids": [packet.ids.forward["tu-1"]],
    }
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def test_replay_case_single_turn_valid_without_tools():
    payload = make_payload()
    outcome = replay_case(build_case(payload=payload))
    assert outcome.execution_error is None
    assert outcome.answer_error is None
    assert outcome.structural_valid is True
    assert outcome.requested_calls == 0
    assert outcome.valid_wrapper_calls == 0
    assert outcome.tool_reports == []
    assert outcome.actual_tool_calls == []
    assert outcome.decoded_answer_present is True
    assert outcome.actual_links == frozenset({("znp-1", "tu-1", "conflicts")})


def test_replay_case_two_turn_executes_saved_tool_call():
    payload = make_payload()
    responses = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [local_tool_call(payload)],
        },
        {
            "role": "assistant",
            "content": local_content(payload),
        },
    ]
    outcome = replay_case(build_case(payload=payload, responses=responses))
    assert outcome.execution_error is None
    assert outcome.structural_valid is True
    assert outcome.requested_calls == 1
    assert outcome.valid_wrapper_calls == 1
    assert len(outcome.tool_reports) == 1
    assert outcome.tool_reports[0]["success"] is True
    assert len(outcome.actual_tool_calls) == 1
    assert outcome.actual_links == frozenset({("znp-1", "tu-1", "conflicts")})


def test_replay_case_invalid_wrapper_stops_before_execution():
    payload = make_payload()
    responses = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "call_1", "type": "not-function", "function": {}}],
        },
        {"role": "assistant", "content": local_content(payload)},
    ]
    outcome = replay_case(build_case(payload=payload, responses=responses))
    assert outcome.execution_error == "invalid_tool_call_wrapper"
    assert outcome.structural_valid is False
    assert outcome.requested_calls == 1
    assert outcome.valid_wrapper_calls == 0
    assert outcome.tool_reports == []
    assert outcome.actual_tool_calls == []
    assert outcome.decoded_answer_present is False


def test_replay_case_tool_execution_failure_still_allows_valid_answer():
    payload = make_payload()
    responses = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [local_tool_call(payload, name="unknown_tool")],
        },
        {"role": "assistant", "content": local_content(payload)},
    ]
    outcome = replay_case(build_case(payload=payload, responses=responses))
    assert outcome.execution_error is None
    assert outcome.structural_valid is True
    assert len(outcome.tool_reports) == 1
    assert outcome.tool_reports[0]["success"] is False
    assert outcome.tool_reports[0]["error"] == "unknown_tool"


def test_replay_case_reports_invalid_final_json():
    payload = make_payload()
    outcome = replay_case(build_case(
        payload=payload,
        responses=[{"role": "assistant", "content": "not-json"}],
    ))
    assert outcome.execution_error is None
    assert outcome.answer_error == "invalid_final_json"
    assert outcome.structural_valid is False
    assert outcome.decoded_answer_present is False
    assert outcome.actual_links == frozenset()


def test_replay_case_never_opens_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    outcome = replay_case(build_case(payload=make_payload()))
    assert outcome.execution_error is None
    assert outcome.structural_valid is True


def test_replay_case_propagates_answer_check_error():
    payload = make_payload()
    answer = json.loads(make_answer_content(payload))
    answer["links"][0]["links"][0]["znp_quote"] = "нет такого текста"
    content = local_content(payload, answer=answer)
    outcome = replay_case(build_case(
        payload=payload,
        responses=[{"role": "assistant", "content": content}],
    ))
    assert outcome.execution_error is None
    assert outcome.structural_valid is False
    assert outcome.answer_error == "invalid_links"
    assert outcome.actual_links == frozenset()


def test_replay_case_broken_payload_returns_outcome():
    broken = BenchmarkCase(
        case_id="broken",
        kind="native_tool_matching",
        payload={
            "phase": "matching",
            "znp_atoms": [{}],
            "tu_candidates": {},
            "text_pool": {},
            "source_pool": {},
        },
        responses=[{"role": "assistant", "content": "{}"}],
        expected=ExpectedResult(tools=[], links=[]),
    )
    outcome = replay_case(broken)
    assert outcome.execution_error is not None
    assert outcome.structural_valid is False
    assert outcome.actual_links == frozenset()
    assert outcome.tool_reports == []
