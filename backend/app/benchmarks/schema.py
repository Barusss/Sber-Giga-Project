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


def _parse_payload(raw: dict, case_id: str) -> dict:
    packet = raw.get("packet")
    if not isinstance(packet, dict):
        raise BenchmarkDatasetError(f"case {case_id}: packet must be an object")
    payload = packet.get("payload")
    if not isinstance(payload, dict):
        raise BenchmarkDatasetError(f"case {case_id}: packet.payload must be an object")
    if payload.get("phase") != "matching":
        raise BenchmarkDatasetError(f"case {case_id}: packet.payload.phase must be 'matching'")
    atoms = payload.get("znp_atoms")
    if not isinstance(atoms, list) or not atoms:
        raise BenchmarkDatasetError(f"case {case_id}: packet.payload.znp_atoms must be a non-empty list")
    for field in ("tu_candidates", "text_pool", "source_pool"):
        if not isinstance(payload.get(field), dict):
            raise BenchmarkDatasetError(f"case {case_id}: packet.payload.{field} must be an object")
    return payload


def _parse_responses(raw: dict, case_id: str) -> list[dict]:
    responses = raw.get("responses")
    if not isinstance(responses, list) or len(responses) not in (1, 2):
        raise BenchmarkDatasetError(
            f"case {case_id}: responses must be a list of 1 or 2 objects",
        )
    if not all(isinstance(response, dict) for response in responses):
        raise BenchmarkDatasetError(f"case {case_id}: responses must contain objects")
    return responses


def _parse_case(raw: object, index: int) -> BenchmarkCase:
    if not isinstance(raw, dict):
        raise BenchmarkDatasetError(f"cases[{index}] must be an object")
    case_id = raw.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip():
        raise BenchmarkDatasetError(f"cases[{index}].case_id must be a non-empty string")
    normalized_id = case_id.strip()
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind.strip() != CASE_KIND:
        raise BenchmarkDatasetError(f"case {normalized_id}: kind must be {CASE_KIND}")
    payload = _parse_payload(raw, normalized_id)
    responses = _parse_responses(raw, normalized_id)
    return BenchmarkCase(
        case_id=normalized_id,
        kind=CASE_KIND,
        payload=payload,
        responses=responses,
        expected=ExpectedResult(tools=[], links=[]),
    )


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
    cases = []
    seen = set()
    for index, raw in enumerate(raw_cases):
        case = _parse_case(raw, index)
        if case.case_id in seen:
            raise BenchmarkDatasetError(f"duplicate case_id: {case.case_id}")
        seen.add(case.case_id)
        cases.append(case)
    return BenchmarkDataset(
        schema_version=version,
        dataset_id=dataset_id.strip(),
        cases=cases,
    )
