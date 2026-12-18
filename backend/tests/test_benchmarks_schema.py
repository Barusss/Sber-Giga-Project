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
