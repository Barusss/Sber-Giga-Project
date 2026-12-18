"""Synthetic offline benchmark fixtures; no private documents or golden data."""
from __future__ import annotations

import json
from pathlib import Path


def make_payload() -> dict:
    return {
        "phase": "matching",
        "text_pool": {
            "t1": "частота 50 ± 0,8 Гц; АРВ сильного действия",
            "t2": "частота 55 Гц; АРВ слабого действия",
            "t3": "Другая установка",
            "t4": "Контекст пункта",
        },
        "source_pool": {
            "s1": {"text_id": "t1"},
            "s2": {"text_id": "t2"},
            "s3": {"text_id": "t3"},
            "s4": {"text_id": "t4"},
        },
        "tu_candidates": {
            "tu-1": {
                "clause_number": "2.4.3",
                "text_id": "t1",
                "source_ids": ["s1"],
                "point_source_ids": ["s1", "s4"],
            },
            "tu-2": {
                "clause_number": "3.1",
                "text_id": "t3",
                "source_ids": ["s3"],
                "point_source_ids": ["s3"],
            },
        },
        "znp_atoms": [
            {
                "id": "znp-1",
                "clause_number": "10.5",
                "text_id": "t2",
                "source_ids": ["s2"],
                "candidate_ids": ["tu-1"],
                "context_candidate_ids": [],
            },
            {
                "id": "znp-2",
                "clause_number": "10.6",
                "text_id": "t3",
                "source_ids": ["s3"],
                "candidate_ids": ["tu-2"],
                "context_candidate_ids": [],
            },
        ],
    }


def default_answer_rows(payload: dict | None = None) -> list[dict]:
    payload = payload or make_payload()
    return [
        {
            "atom_id": "znp-1",
            "role": "technical",
            "role_reason": "Проверено",
            "search_more": False,
            "links": [{
                "requirement_id": "tu-1",
                "relation": "conflicts",
                "tu_quote": payload["text_pool"]["t1"],
                "znp_quote": payload["text_pool"]["t2"],
                "reasoning": "Различаются",
            }],
        },
        {
            "atom_id": "znp-2",
            "role": "technical",
            "role_reason": "Проверено",
            "search_more": False,
            "links": [],
        },
    ]


def make_answer_content(payload: dict | None = None, *, rows: list[dict] | None = None) -> str:
    if rows is None:
        rows = default_answer_rows(payload)
    return json.dumps({"links": rows}, ensure_ascii=False)


def make_local_answer_content(payload: dict | None = None, *, rows: list[dict] | None = None) -> str:
    if rows is None:
        rows = default_answer_rows(payload)
    from app.requirements.compact_payload import compact_request

    _, ids = compact_request(payload or make_payload(), records=True)
    return json.dumps(ids.encode({"links": rows}), ensure_ascii=False)


def make_case(case_id: str = "case-1", **overrides) -> dict:
    payload = overrides.pop("payload", None) or make_payload()
    expected = overrides.pop("expected", None)
    if expected is None:
        expected = {
            "tools": [],
            "links": [{"atom_id": "znp-1", "requirement_id": "tu-1", "relation": "conflicts"}],
            "forbidden_links": [],
            "link_mode": "exact",
        }
    responses = overrides.pop("responses", None)
    if responses is None:
        responses = [{"role": "assistant", "content": make_local_answer_content(payload)}]
    case = {
        "case_id": case_id,
        "kind": "native_tool_matching",
        "packet": {"payload": payload},
        "responses": responses,
        "expected": expected,
    }
    case.update(overrides)
    return case


def make_dataset(*cases: dict, dataset_id: str = "synthetic-private-001") -> dict:
    return {
        "schema_version": 1,
        "dataset_id": dataset_id,
        "cases": list(cases) or [make_case()],
    }


def write_json(path: Path, data: object) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
