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


def raw_case(case_id="case-1", **overrides):
    case = {
        "case_id": case_id,
        "kind": CASE_KIND,
        "packet": {
            "payload": {
                "phase": "matching",
                "znp_atoms": [{"id": "A1"}],
                "tu_candidates": {"R1": {"clause_number": "1.1"}},
                "text_pool": {"t1": "Текст"},
                "source_pool": {"s1": {"text_id": "t1"}},
            },
        },
        "responses": [{"role": "assistant", "content": "{\"links\": []}"}],
        "expected": {"tools": [], "links": [], "forbidden_links": [], "link_mode": "exact"},
    }
    case.update(overrides)
    return case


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
