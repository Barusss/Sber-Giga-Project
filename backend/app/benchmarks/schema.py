"""Schema constants and dataclasses for offline benchmark datasets."""
from __future__ import annotations

from dataclasses import dataclass, field

SCHEMA_VERSION = 1
CASE_KIND = "native_tool_matching"
RELATIONS = frozenset({"supports", "partial", "conflicts"})
LINK_MODES = frozenset({"exact", "subset"})


class BenchmarkDatasetError(ValueError):
    """Raised when a benchmark dataset or one of its cases is invalid."""


@dataclass(frozen=True)
class ExpectedToolCall:
    name: str
    arguments: dict


@dataclass(frozen=True)
class ExpectedLink:
    atom_id: str
    requirement_id: str
    relation: str


@dataclass(frozen=True)
class ExpectedResult:
    tools: list[ExpectedToolCall]
    links: list[ExpectedLink]
    forbidden_links: list[ExpectedLink] = field(default_factory=list)
    link_mode: str = "exact"


@dataclass(frozen=True)
class BenchmarkCase:
    case_id: str
    kind: str
    payload: dict
    responses: list[dict]
    expected: ExpectedResult
    provider_latency_ms: float | None = None


@dataclass(frozen=True)
class BenchmarkDataset:
    schema_version: int
    dataset_id: str
    cases: list[BenchmarkCase]


def parse_dataset(data: object) -> BenchmarkDataset:
    if not isinstance(data, dict):
        raise BenchmarkDatasetError("dataset root must be an object")
    version = data.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise BenchmarkDatasetError(f"schema_version must be {SCHEMA_VERSION}")
    dataset_id = data.get("dataset_id")
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise BenchmarkDatasetError("dataset_id must be a non-empty string")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise BenchmarkDatasetError("cases must be a non-empty list")
    return BenchmarkDataset(
        schema_version=version,
        dataset_id=dataset_id.strip(),
        cases=[],
    )
