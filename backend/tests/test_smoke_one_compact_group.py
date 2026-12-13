"""Offline safety and semantic control regressions for the single-call smoke."""
import httpx
import pytest

from app.ai.deepseek import DeepSeekAPIError
from scripts.smoke_one_compact_group import OnePost, prepare_packet, summarize


def test_one_post_never_retries():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"usage": {"total_tokens": 10}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        one = OnePost(http)
        one.post("https://example.test/chat/completions")
        with pytest.raises(DeepSeekAPIError, match="second HTTP attempt forbidden"):
            one.post("https://example.test/chat/completions")
        assert len(calls) == one.attempts == 1


def test_requires_point_context_and_checks_both_conflicts():
    tu = "частота 50 ± 0,8 Гц; АРВ сильного действия"
    znp = "частота 55 Гц; АРВ слабого действия"
    payload = {
        "phase": "matching",
        "text_pool": {"t1": tu, "t2": znp, "t3": "Другой текст"},
        "source_pool": {"s1": {"text_id": "t1"}, "s2": {"text_id": "t2"}, "s3": {"text_id": "t3"}},
        "tu_candidates": {"tu-1": {"clause_number": "2.4.3", "text_id": "t1", "source_ids": ["s1"]}},
        "znp_atoms": [
            {"id": "znp-1", "clause_number": "10.5", "text_id": "t2", "source_ids": ["s2"],
             "candidate_ids": ["tu-1"], "context_candidate_ids": []},
            {"id": "znp-2", "clause_number": "10.6", "text_id": "t3", "source_ids": ["s3"],
             "candidate_ids": ["tu-1"], "context_candidate_ids": []},
        ],
    }
    assert prepare_packet(payload, "10.5", 220000) is None
    payload["tu_candidates"]["tu-1"]["point_source_ids"] = ["s1"]
    packet = prepare_packet(payload, "10.5", 220000)
    assert packet is not None
    row = {"atom_id": "znp-1", "role": "technical", "role_reason": "Проверено", "search_more": False,
           "part_checks": [{"part": 1, "status": "linked"}, {"part": 2, "status": "linked"}],
           "links": [{"requirement_id": "tu-1", "relation": "conflicts", "tu_quote": tu,
                      "znp_quote": znp, "reasoning": "Разные параметры"}]}
    another = {"atom_id": "znp-2", "role": "technical", "role_reason": "Проверено",
               "links": [], "search_more": False}
    summary = summarize(packet, {"links": [row, another]})
    assert summary["structural_pass"]
    assert summary["semantic_controls_pass"]
    row["links"][0]["relation"] = "partial"
    assert not summarize(packet, {"links": [row, another]})["semantic_controls_pass"]
