"""Synthetic offline benchmark fixtures; no private documents or golden data."""
from __future__ import annotations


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
