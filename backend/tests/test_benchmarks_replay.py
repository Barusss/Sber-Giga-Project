"""Offline benchmark replay and synthetic fixture tests."""
import json

import pytest

from app.benchmarks import replay
from app.benchmarks.replay import ReplayError, parse_final_answer, reconstruct_packet
from app.requirements.compact_payload import compact_request
from app.requirements.matching_tools import MatchingTools, expand_records
from benchmark_fixtures import make_payload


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
