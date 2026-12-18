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
