"""Offline validation, normalization and matching of native tool calls."""
from __future__ import annotations

from dataclasses import dataclass
import json

from app.requirements.matching_tools import MatchingTools

from .schema import ExpectedToolCall

MAX_TOOL_CALLS = 12
_ID_ARGUMENT_FIELDS = frozenset({"atom_id", "requirement_ids"})


@dataclass(frozen=True)
class ToolCallBatch:
    requested: int
    valid_calls: list[dict]
    valid_count: int
    error: str | None


def validate_tool_calls(raw_calls: object) -> ToolCallBatch:
    if raw_calls is None:
        return ToolCallBatch(requested=0, valid_calls=[], valid_count=0, error=None)
    if not isinstance(raw_calls, list):
        return ToolCallBatch(
            requested=0,
            valid_calls=[],
            valid_count=0,
            error="tool_calls_not_list",
        )
    requested = len(raw_calls)
    if requested > MAX_TOOL_CALLS:
        return ToolCallBatch(
            requested=requested,
            valid_calls=[],
            valid_count=0,
            error="too_many_tool_calls",
        )
    seen_ids = set()
    for call in raw_calls:
        if not isinstance(call, dict):
            return _invalid_wrapper(requested)
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id.strip() or call_id in seen_ids:
            return _invalid_wrapper(requested)
        if call.get("type") != "function":
            return _invalid_wrapper(requested)
        if not isinstance(call.get("function"), dict):
            return _invalid_wrapper(requested)
        seen_ids.add(call_id)
    return ToolCallBatch(
        requested=requested,
        valid_calls=list(raw_calls),
        valid_count=requested,
        error=None,
    )


def _invalid_wrapper(requested: int) -> ToolCallBatch:
    return ToolCallBatch(
        requested=requested,
        valid_calls=[],
        valid_count=0,
        error="invalid_tool_call_wrapper",
    )


def execute_tool_calls(tools: MatchingTools, calls: list[dict]) -> list[dict]:
    reports = []
    for call in calls:
        function = call["function"]
        _, report = tools.execute(function.get("name"), function.get("arguments"))
        reports.append(report)
    return reports


def normalize_tool_arguments(
    arguments: dict,
    *,
    id_map: dict[str, str] | None = None,
) -> dict:
    if not isinstance(arguments, dict):
        raise ValueError("tool arguments must be an object")

    def walk(value: object, key: str | None = None) -> object:
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in sorted(value.items())}
        if isinstance(value, list):
            items = [walk(v, key) for v in value]
            if key == "requirement_ids" and all(isinstance(v, str) for v in items):
                return sorted(items)
            return items
        if (
            id_map is not None
            and key in _ID_ARGUMENT_FIELDS
            and isinstance(value, str)
        ):
            return id_map.get(value, value)
        return value

    return walk(arguments)


def normalize_tool_call(
    name: str,
    arguments: object,
    *,
    id_map: dict[str, str] | None = None,
) -> tuple | None:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (TypeError, ValueError):
            return None
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return None
    normalized = normalize_tool_arguments(arguments, id_map=id_map)
    canonical = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return (name, canonical)


def normalize_expected_call(call: ExpectedToolCall) -> tuple:
    signature = normalize_tool_call(call.name, call.arguments)
    if signature is None:
        raise ValueError("expected tool call must contain object arguments")
    return signature
