"""Offline validation, normalization and matching of native tool calls."""
from __future__ import annotations

from dataclasses import dataclass

from app.requirements.matching_tools import MatchingTools

MAX_TOOL_CALLS = 12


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
