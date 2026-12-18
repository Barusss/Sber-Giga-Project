"""Offline replay of saved native tool-calling matching responses."""
from __future__ import annotations

import json
from dataclasses import dataclass

from app.requirements.compact_payload import LocalIds, compact_request
from app.requirements.matching_tools import MatchingTools, expand_records

from .answer_checks import check_answer
from .schema import BenchmarkCase
from .tool_calls import execute_tool_calls, validate_tool_calls


class ReplayError(ValueError):
    """Raised when a saved case cannot be replayed offline."""


@dataclass(frozen=True)
class ReplayPacket:
    encoded: str
    ids: LocalIds
    tools: MatchingTools


def reconstruct_packet(payload: dict) -> ReplayPacket:
    try:
        encoded, ids = compact_request(payload, records=True)
        decoded = json.loads(encoded)
        expanded = expand_records(decoded)
        roundtrip = ids.decode(expanded)
        if roundtrip != payload:
            raise ReplayError("packet_roundtrip_mismatch")
        tools = MatchingTools(decoded)
    except ReplayError:
        raise
    except Exception as exc:
        raise ReplayError("packet_roundtrip_mismatch") from exc
    return ReplayPacket(encoded=encoded, ids=ids, tools=tools)


def parse_final_answer(
    responses: list[dict],
    ids: LocalIds,
) -> tuple[dict | None, str | None]:
    if not responses:
        return None, "missing_final_content"
    final = responses[-1]
    content = final.get("content") if isinstance(final, dict) else None
    if not isinstance(content, str):
        return None, "missing_final_content"
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError):
        return None, "invalid_final_json"
    if not isinstance(parsed, dict):
        return None, "final_not_object"
    return ids.decode(parsed), None


@dataclass(frozen=True)
class ReplayOutcome:
    execution_error: str | None
    structural_valid: bool
    actual_links: frozenset[tuple[str, str, str]]
    requested_calls: int
    valid_wrapper_calls: int
    tool_reports: list[dict]
    actual_tool_calls: list[dict]
    decoded_answer_present: bool
    answer_error: str | None


def _outcome(
    *,
    execution_error: str | None = None,
    structural_valid: bool = False,
    actual_links: frozenset[tuple[str, str, str]] = frozenset(),
    requested_calls: int = 0,
    valid_wrapper_calls: int = 0,
    tool_reports: list[dict] | None = None,
    actual_tool_calls: list[dict] | None = None,
    decoded_answer_present: bool = False,
    answer_error: str | None = None,
) -> ReplayOutcome:
    return ReplayOutcome(
        execution_error=execution_error,
        structural_valid=structural_valid,
        actual_links=actual_links,
        requested_calls=requested_calls,
        valid_wrapper_calls=valid_wrapper_calls,
        tool_reports=tool_reports or [],
        actual_tool_calls=actual_tool_calls or [],
        decoded_answer_present=decoded_answer_present,
        answer_error=answer_error,
    )


def replay_case(case: BenchmarkCase) -> ReplayOutcome:
    try:
        packet = reconstruct_packet(case.payload)
    except ReplayError as exc:
        return _outcome(execution_error=str(exc) or "packet_roundtrip_mismatch")
    except Exception:
        return _outcome(execution_error="packet_roundtrip_mismatch")

    requested_calls = 0
    valid_wrapper_calls = 0
    tool_reports: list[dict] = []
    actual_tool_calls: list[dict] = []
    if len(case.responses) == 2:
        first = case.responses[0]
        raw_calls = first.get("tool_calls") if isinstance(first, dict) else None
        batch = validate_tool_calls(raw_calls)
        requested_calls = batch.requested
        valid_wrapper_calls = batch.valid_count
        if batch.error is not None:
            return _outcome(
                execution_error=batch.error,
                requested_calls=requested_calls,
                valid_wrapper_calls=0,
            )
        actual_tool_calls = list(batch.valid_calls)
        try:
            tool_reports = execute_tool_calls(packet.tools, batch.valid_calls)
        except Exception:
            return _outcome(
                execution_error="tool_execution_failed",
                requested_calls=requested_calls,
                valid_wrapper_calls=valid_wrapper_calls,
                actual_tool_calls=actual_tool_calls,
            )

    try:
        decoded, answer_error = parse_final_answer(case.responses, packet.ids)
    except Exception:
        decoded, answer_error = None, "invalid_final_json"
    if answer_error is not None or decoded is None:
        return _outcome(
            execution_error=None,
            requested_calls=requested_calls,
            valid_wrapper_calls=valid_wrapper_calls,
            tool_reports=tool_reports,
            actual_tool_calls=actual_tool_calls,
            answer_error=answer_error or "invalid_final_json",
        )

    try:
        check = check_answer(case.payload, decoded)
    except Exception:
        return _outcome(
            execution_error=None,
            requested_calls=requested_calls,
            valid_wrapper_calls=valid_wrapper_calls,
            tool_reports=tool_reports,
            actual_tool_calls=actual_tool_calls,
            decoded_answer_present=True,
            answer_error="invalid_answer",
        )
    return _outcome(
        execution_error=None,
        structural_valid=check.valid,
        actual_links=check.actual_links,
        requested_calls=requested_calls,
        valid_wrapper_calls=valid_wrapper_calls,
        tool_reports=tool_reports,
        actual_tool_calls=actual_tool_calls,
        decoded_answer_present=True,
        answer_error=None if check.valid else check.error,
    )
