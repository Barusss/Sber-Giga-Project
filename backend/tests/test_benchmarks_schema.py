"""Schema validation tests for offline benchmark datasets."""
from app.benchmarks.schema import (
    BenchmarkDatasetError,
    CASE_KIND,
    LINK_MODES,
    RELATIONS,
    SCHEMA_VERSION,
)


def test_schema_constants_and_error():
    assert SCHEMA_VERSION == 1
    assert CASE_KIND == "native_tool_matching"
    assert RELATIONS == frozenset({"supports", "partial", "conflicts"})
    assert LINK_MODES == frozenset({"exact", "subset"})
    assert issubclass(BenchmarkDatasetError, ValueError)
