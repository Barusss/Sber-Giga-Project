"""Schema validation tests for offline benchmark datasets."""
from dataclasses import FrozenInstanceError

import pytest

from app.benchmarks.schema import (
    BenchmarkCase,
    BenchmarkDataset,
    BenchmarkDatasetError,
    CASE_KIND,
    ExpectedLink,
    ExpectedResult,
    ExpectedToolCall,
    LINK_MODES,
    RELATIONS,
    SCHEMA_VERSION,
    parse_dataset,
)


def raw_payload(**overrides):
    payload = {
        "phase": "matching",
        "znp_atoms": [{"id": "A1"}],
        "tu_candidates": {"R1": {"clause_number": "1.1"}},
        "text_pool": {"t1": "Текст"},
        "source_pool": {"s1": {"text_id": "t1"}},
    }
    payload.update(overrides)
    return payload


def raw_case(case_id="case-1", **overrides):
    case = {
        "case_id": case_id,
        "kind": CASE_KIND,
        "packet": {"payload": raw_payload()},
        "responses": [{"role": "assistant", "content": "{\"links\": []}"}],
        "expected": {"tools": [], "links": [], "forbidden_links": [], "link_mode": "exact"},
    }
    case.update(overrides)
    return case


def raw_expected(**overrides):
    expected = {"tools": [], "links": [], "forbidden_links": [], "link_mode": "exact"}
    expected.update(overrides)
    return expected


def raw_dataset(*cases):
    return {"schema_version": 1, "dataset_id": "ds-1", "cases": list(cases) or [raw_case()]}


def test_schema_constants_and_error():
    assert SCHEMA_VERSION == 1
    assert CASE_KIND == "native_tool_matching"
    assert RELATIONS == frozenset({"supports", "partial", "conflicts"})
    assert LINK_MODES == frozenset({"exact", "subset"})
    assert issubclass(BenchmarkDatasetError, ValueError)


def test_schema_dataclasses_defaults_and_frozen():
    tool = ExpectedToolCall(name="verify_params", arguments={"atom_id": "A1", "requirement_ids": ["R1"]})
    link = ExpectedLink(atom_id="A1", requirement_id="R1", relation="supports")
    expected = ExpectedResult(tools=[tool], links=[link])
    assert expected.forbidden_links == []
    assert expected.link_mode == "exact"

    case = BenchmarkCase(
        case_id="case-1",
        kind=CASE_KIND,
        payload={"phase": "matching"},
        responses=[{"role": "assistant", "content": "{}"}],
        expected=expected,
    )
    assert case.provider_latency_ms is None
    dataset = BenchmarkDataset(schema_version=SCHEMA_VERSION, dataset_id="ds-1", cases=[case])
    assert dataset.cases == [case]

    with pytest.raises(FrozenInstanceError):
        expected.link_mode = "subset"


@pytest.mark.parametrize("data, fragment", [
    ([], "root"),
    ({"schema_version": True, "dataset_id": "ds", "cases": [{}]}, "schema_version"),
    ({"schema_version": 2, "dataset_id": "ds", "cases": [{}]}, "schema_version"),
    ({"schema_version": 1, "dataset_id": "", "cases": [{}]}, "dataset_id"),
    ({"schema_version": 1, "dataset_id": 123, "cases": [{}]}, "dataset_id"),
    ({"schema_version": 1, "dataset_id": "ds", "cases": "bad"}, "cases"),
    ({"schema_version": 1, "dataset_id": "ds", "cases": []}, "cases"),
])
def test_parse_dataset_rejects_invalid_root(data, fragment):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(data)
    assert fragment in str(exc.value)


@pytest.mark.parametrize("case, fragment", [
    (raw_case(case_id=""), "case_id"),
    (raw_case(case_id=5), "case_id"),
    (raw_case(kind="other"), "kind"),
    (raw_case(kind=" native_tool_matching "), "kind"),
])
def test_parse_dataset_rejects_invalid_case_identity(case, fragment):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(case))
    assert fragment in str(exc.value)


def test_parse_dataset_rejects_duplicate_case_ids():
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(raw_case("case-1"), raw_case("case-1")))
    assert "case-1" in str(exc.value)


def test_parse_dataset_preserves_valid_case_identity():
    dataset = parse_dataset({
        "schema_version": 1,
        "dataset_id": " ds ",
        "cases": [raw_case(" case-1 ")],
    })
    assert dataset.dataset_id == "ds"
    assert [case.case_id for case in dataset.cases] == ["case-1"]
    assert dataset.cases[0].kind == CASE_KIND


@pytest.mark.parametrize("case, fragment", [
    ({k: v for k, v in raw_case().items() if k != "packet"}, "packet"),
    (raw_case(packet=[]), "packet"),
    (raw_case(packet={}), "packet.payload"),
    (raw_case(packet={"payload": []}), "packet.payload"),
    (raw_case(packet={"payload": raw_payload(phase="targeted")}), "phase"),
    (raw_case(packet={"payload": raw_payload(znp_atoms=[])}), "znp_atoms"),
    (raw_case(packet={"payload": raw_payload(znp_atoms="bad")}), "znp_atoms"),
    (raw_case(packet={"payload": raw_payload(tu_candidates=[])}), "tu_candidates"),
    (raw_case(packet={"payload": raw_payload(text_pool=[])}), "text_pool"),
    (raw_case(packet={"payload": raw_payload(source_pool=[])}), "source_pool"),
])
def test_parse_dataset_rejects_invalid_packet_payload(case, fragment):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(case))
    message = str(exc.value)
    assert "case-1" in message or "cases[0]" in message
    assert fragment in message


@pytest.mark.parametrize("responses", ["bad", [], [{}, {}, {}], ["bad"]])
def test_parse_dataset_rejects_invalid_responses(responses):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(raw_case(responses=responses)))
    assert "responses" in str(exc.value)


def test_parse_dataset_accepts_one_or_two_saved_responses_with_arbitrary_tool_calls():
    single = parse_dataset(raw_dataset(raw_case()))
    assert len(single.cases[0].responses) == 1

    two = raw_case(responses=[
        {"role": "assistant", "content": None, "tool_calls": "not-a-list"},
        {"role": "assistant", "content": "{\"links\": []}"},
    ])
    parsed = parse_dataset(raw_dataset(two))
    assert len(parsed.cases[0].responses) == 2
    assert parsed.cases[0].responses[0]["tool_calls"] == "not-a-list"


def test_parse_dataset_rejects_missing_expected():
    case = raw_case()
    del case["expected"]
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(case))
    assert "expected" in str(exc.value)


@pytest.mark.parametrize("expected, fragment", [
    ("bad", "expected"),
    ({"links": []}, "expected.tools"),
    (raw_expected(tools="bad"), "expected.tools"),
    (raw_expected(tools=["bad"]), "expected.tools"),
    (raw_expected(tools=[{"name": "", "arguments": {}}]), "name"),
    (raw_expected(tools=[{"name": 5, "arguments": {}}]), "name"),
    (raw_expected(tools=[{"name": "verify_params", "arguments": "bad"}]), "arguments"),
    (raw_expected(tools=[{"name": "verify_params", "arguments": {}, "extra": 1}]), "expected.tools"),
    (raw_expected(tools=[{"name": "verify_params"}]), "expected.tools"),
])
def test_parse_dataset_rejects_invalid_expected_tools(expected, fragment):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(raw_case(expected=expected)))
    message = str(exc.value)
    assert "case-1" in message or "cases[0]" in message
    assert fragment in message


def test_parse_dataset_parses_expected_tools():
    expected = raw_expected(tools=[{
        "name": " verify_params ",
        "arguments": {"atom_id": "A1", "requirement_ids": ["R1"]},
    }])
    parsed = parse_dataset(raw_dataset(raw_case(expected=expected)))
    tool = parsed.cases[0].expected.tools[0]
    assert tool.name == "verify_params"
    assert tool.arguments == {"atom_id": "A1", "requirement_ids": ["R1"]}


@pytest.mark.parametrize("expected, fragment", [
    ({"tools": []}, "expected.links"),
    (raw_expected(links="bad"), "expected.links"),
    (raw_expected(links=["bad"]), "expected.links"),
    (raw_expected(links=[{"atom_id": "", "requirement_id": "R1", "relation": "supports"}]), "atom_id"),
    (raw_expected(links=[{"atom_id": "A1", "requirement_id": 5, "relation": "supports"}]), "requirement_id"),
    (raw_expected(links=[{"atom_id": "A1", "requirement_id": "R1", "relation": ""}]), "relation"),
    (raw_expected(links=[{"atom_id": "A1", "requirement_id": "R1", "relation": "unknown"}]), "relation"),
    (raw_expected(links=[{"atom_id": "A1", "requirement_id": "R1"}]), "expected.links"),
    (raw_expected(forbidden_links="bad"), "expected.forbidden_links"),
    (raw_expected(forbidden_links=["bad"]), "expected.forbidden_links"),
    (raw_expected(link_mode="other"), "link_mode"),
    (raw_expected(
        links=[{"atom_id": "A1", "requirement_id": "R1", "relation": "supports"}],
        forbidden_links=[{"atom_id": "A1", "requirement_id": "R1", "relation": "supports"}],
    ), "forbidden_links"),
])
def test_parse_dataset_rejects_invalid_expected_links(expected, fragment):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(raw_case(expected=expected)))
    assert fragment in str(exc.value)


def test_parse_dataset_parses_expected_links_and_defaults():
    expected = {
        "tools": [],
        "links": [{"atom_id": "A1", "requirement_id": "R1", "relation": "supports"}],
    }
    parsed = parse_dataset(raw_dataset(raw_case(expected=expected)))
    exp = parsed.cases[0].expected
    assert exp.links == [ExpectedLink(atom_id="A1", requirement_id="R1", relation="supports")]
    assert exp.forbidden_links == []
    assert exp.link_mode == "exact"

    subset = parse_dataset(raw_dataset(raw_case(expected={**expected, "link_mode": "subset"})))
    assert subset.cases[0].expected.link_mode == "subset"


@pytest.mark.parametrize(
    "value",
    ["bad", True, False, -0.1, float("nan"), float("inf"), float("-inf"), 10**400],
)
def test_parse_dataset_rejects_invalid_provider_latency(value):
    with pytest.raises(BenchmarkDatasetError) as exc:
        parse_dataset(raw_dataset(raw_case(provider_latency_ms=value)))
    assert "provider_latency_ms" in str(exc.value)


def test_parse_dataset_accepts_valid_provider_latency():
    zero = parse_dataset(raw_dataset(raw_case(provider_latency_ms=0)))
    assert zero.cases[0].provider_latency_ms == 0
    missing = parse_dataset(raw_dataset(raw_case(provider_latency_ms=None)))
    assert missing.cases[0].provider_latency_ms is None
    value = parse_dataset(raw_dataset(raw_case(provider_latency_ms=12.5)))
    assert value.cases[0].provider_latency_ms == 12.5
