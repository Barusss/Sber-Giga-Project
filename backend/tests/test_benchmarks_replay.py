"""Offline benchmark replay and synthetic fixture tests."""
import json

import pytest

from app.benchmarks import replay
from app.benchmarks.replay import ReplayError, reconstruct_packet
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
