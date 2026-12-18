"""Schema constants and dataclasses for offline benchmark datasets."""
from __future__ import annotations

from dataclasses import dataclass, field
import math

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
        raise BenchmarkDatasetError(f"case {case_id}: packet должен быть объектом")
    payload = packet.get("payload")
    if not isinstance(payload, dict):
        raise BenchmarkDatasetError(f"case {case_id}: packet.payload должен быть объектом")
    if payload.get("phase") != "matching":
        raise BenchmarkDatasetError(
            f"case {case_id}: packet.payload.phase должен быть 'matching'",
        )
    atoms = payload.get("znp_atoms")
    if not isinstance(atoms, list) or not atoms:
        raise BenchmarkDatasetError(
            f"case {case_id}: packet.payload.znp_atoms должен быть непустым списком",
        )
    for field in ("tu_candidates", "text_pool", "source_pool"):
        if not isinstance(payload.get(field), dict):
            raise BenchmarkDatasetError(
                f"case {case_id}: packet.payload.{field} должен быть объектом",
            )
    return payload


def _parse_expected_tools(raw_tools: object, case_id: str) -> list[ExpectedToolCall]:
    if not isinstance(raw_tools, list):
        raise BenchmarkDatasetError(f"case {case_id}: expected.tools должен быть списком")
    tools = []
    for index, item in enumerate(raw_tools):
        if not isinstance(item, dict) or set(item) != {"name", "arguments"}:
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.tools[{index}] должен содержать name и arguments",
            )
        name = item["name"]
        if not isinstance(name, str) or not name.strip():
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.tools[{index}].name должен быть непустой строкой",
            )
        arguments = item["arguments"]
        if not isinstance(arguments, dict):
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.tools[{index}].arguments должен быть объектом",
            )
        tools.append(ExpectedToolCall(name=name.strip(), arguments=arguments))
    return tools


def _parse_link_list(value: object, field: str, case_id: str) -> list[ExpectedLink]:
    if not isinstance(value, list):
        raise BenchmarkDatasetError(f"case {case_id}: expected.{field} должен быть списком")
    links = []
    for index, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"atom_id", "requirement_id", "relation"}:
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.{field}[{index}] должен содержать "
                "atom_id, requirement_id и relation",
            )
        atom_id = item["atom_id"]
        requirement_id = item["requirement_id"]
        relation = item["relation"]
        if not isinstance(atom_id, str) or not atom_id.strip():
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.{field}[{index}].atom_id должен быть непустой строкой",
            )
        if not isinstance(requirement_id, str) or not requirement_id.strip():
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.{field}[{index}].requirement_id должен быть "
                "непустой строкой",
            )
        if not isinstance(relation, str) or relation not in RELATIONS:
            raise BenchmarkDatasetError(
                f"case {case_id}: expected.{field}[{index}].relation не поддерживается",
            )
        links.append(ExpectedLink(
            atom_id=atom_id.strip(),
            requirement_id=requirement_id.strip(),
            relation=relation,
        ))
    return links


def _parse_expected(raw: dict, case_id: str) -> ExpectedResult:
    expected = raw.get("expected")
    if not isinstance(expected, dict):
        raise BenchmarkDatasetError(f"case {case_id}: expected должен быть объектом")
    tools = _parse_expected_tools(expected.get("tools"), case_id)
    links = _parse_link_list(expected.get("links"), "links", case_id)
    forbidden = _parse_link_list(expected.get("forbidden_links", []), "forbidden_links", case_id)
    link_mode = expected.get("link_mode", "exact")
    if not isinstance(link_mode, str) or link_mode not in LINK_MODES:
        raise BenchmarkDatasetError(
            f"case {case_id}: expected.link_mode должен быть одним из exact, subset",
        )
    links_set = {(link.atom_id, link.requirement_id, link.relation) for link in links}
    forbidden_set = {(link.atom_id, link.requirement_id, link.relation) for link in forbidden}
    if links_set & forbidden_set:
        raise BenchmarkDatasetError(
            f"case {case_id}: expected.forbidden_links не должен пересекаться с expected.links",
        )
    return ExpectedResult(
        tools=tools,
        links=links,
        forbidden_links=forbidden,
        link_mode=link_mode,
    )


def _parse_provider_latency(raw: dict, case_id: str) -> float | None:
    if "provider_latency_ms" not in raw or raw.get("provider_latency_ms") is None:
        return None
    value = raw.get("provider_latency_ms")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkDatasetError(
            f"case {case_id}: provider_latency_ms должен быть конечным числом >= 0",
        )
    try:
        number = float(value)
    except OverflowError:
        raise BenchmarkDatasetError(
            f"case {case_id}: provider_latency_ms должен быть конечным числом >= 0",
        ) from None
    if not math.isfinite(number) or number < 0:
        raise BenchmarkDatasetError(
            f"case {case_id}: provider_latency_ms должен быть конечным числом >= 0",
        )
    return number


def _parse_responses(raw: dict, case_id: str) -> list[dict]:
    responses = raw.get("responses")
    if not isinstance(responses, list) or len(responses) not in (1, 2):
        raise BenchmarkDatasetError(
            f"case {case_id}: responses должен быть списком из 1 или 2 объектов",
        )
    if not all(isinstance(response, dict) for response in responses):
        raise BenchmarkDatasetError(f"case {case_id}: responses должен содержать объекты")
    return responses


def _parse_case(raw: object, index: int) -> BenchmarkCase:
    if not isinstance(raw, dict):
        raise BenchmarkDatasetError(f"cases[{index}] должен быть объектом")
    case_id = raw.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip():
        raise BenchmarkDatasetError(f"cases[{index}].case_id должен быть непустой строкой")
    normalized_id = case_id.strip()
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind != CASE_KIND:
        raise BenchmarkDatasetError(f"case {normalized_id}: kind должен быть {CASE_KIND}")
    payload = _parse_payload(raw, normalized_id)
    responses = _parse_responses(raw, normalized_id)
    expected = _parse_expected(raw, normalized_id)
    provider_latency_ms = _parse_provider_latency(raw, normalized_id)
    return BenchmarkCase(
        case_id=normalized_id,
        kind=CASE_KIND,
        payload=payload,
        responses=responses,
        expected=expected,
        provider_latency_ms=provider_latency_ms,
    )


def parse_dataset(data: object) -> BenchmarkDataset:
    if not isinstance(data, dict):
        raise BenchmarkDatasetError("корень датасета (root) должен быть объектом")
    version = data.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise BenchmarkDatasetError(f"schema_version должен быть {SCHEMA_VERSION}")
    dataset_id = data.get("dataset_id")
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise BenchmarkDatasetError("dataset_id должен быть непустой строкой")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise BenchmarkDatasetError("cases должен быть непустым списком")
    cases = []
    seen = set()
    for index, raw in enumerate(raw_cases):
        case = _parse_case(raw, index)
        if case.case_id in seen:
            raise BenchmarkDatasetError(f"повторяющийся case_id: {case.case_id}")
        seen.add(case.case_id)
        cases.append(case)
    return BenchmarkDataset(
        schema_version=version,
        dataset_id=dataset_id.strip(),
        cases=cases,
    )
