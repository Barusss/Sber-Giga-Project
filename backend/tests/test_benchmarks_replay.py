"""Offline benchmark replay and synthetic fixture tests."""
import json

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
