"""Offline replay of saved native tool-calling matching responses."""
from __future__ import annotations

import json
from dataclasses import dataclass

from app.requirements.compact_payload import LocalIds, compact_request
from app.requirements.matching_tools import MatchingTools, expand_records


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
