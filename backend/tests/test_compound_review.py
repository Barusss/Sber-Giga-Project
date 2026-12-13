"""Offline regression: do not stop after the first matching characteristic."""
import json

import pytest

from app.ai.embeddings import EmbeddingService
from app.core.config import settings
from app.requirements.grouped_matching import (
    CONDITION_PROMPT, add_review_parts, build_payload, encode_payload, group_prompt,
    prepare_group_request, review_parts, validate_part_checks,
)
from app.requirements.znp_first import ZnPFirstAgent
from test_compact_payload import expand_records, expand_text
from test_stage_batching import tu
from test_znp_first import atom


def test_reading_parts_keep_exact_text_and_do_not_change_old_request():
    item = atom(1, "Генератор, мощность 150 кВт;\nЧастота 50,5 Гц. АРВ сильного действия.")
    parts = review_parts(item.text)
    assert parts == ["Генератор, мощность 150 кВт", "Частота 50,5 Гц.", "АРВ сильного действия."]
    rows = [(item, [], [])]
    legacy_prompt, legacy_body, _ = prepare_group_request(rows)
    assert legacy_prompt == group_prompt(rows)
    assert legacy_body == encode_payload(rows)
    assert "review_parts" not in json.loads(legacy_body)["znp_atoms"][0]
    prompt, body, ids = prepare_group_request(rows, compact_format=True, review_conditions=True)
    assert CONDITION_PROMPT in prompt
    restored = ids.decode(expand_records(json.loads(body)))
    assert restored == add_review_parts(build_payload(rows))
    row = restored["znp_atoms"][0]
    assert restored["text_pool"][row["text_id"]] == item.text
    assert [restored["text_pool"][p["text_id"]] for p in row["review_parts"]] == parts


def test_checklist_cannot_claim_coverage_from_an_unrelated_quote():
    text = "Мощность 150 кВт; Частота 55 Гц; АРВ слабого действия"
    decision = {"role": "technical", "part_checks": [
        {"part": 1, "status": "linked"},
        {"part": 2, "status": "linked"},
        {"part": 3, "status": "context"},
        {"part": 99, "status": "linked"},
    ]}
    rows = validate_part_checks(text, decision, [{"quote": "Мощность 150 кВт"}])
    assert [r["status"] for r in rows] == ["linked", "unreviewed", "context"]
    # Numeric technical parts cannot be hidden as context. Malformed or repeated
    # checklist entries must not discard the accepted citation.
    decision["part_checks"] = [
        {"part": 1, "status": "linked"},
        {"part": 2, "status": "context"},
        {"part": 3, "status": {}},
        {"part": 3, "status": "not_found"},
    ]
    assert [r["status"] for r in validate_part_checks(text, decision, [
        {"quote": "Мощность 150 кВт"}
    ])] == ["linked", "uncertain", "unreviewed"]


@pytest.mark.parametrize("omit_second", [False, True])
def test_distinct_links_same_pair_survive_and_unchecked_part_is_visible(monkeypatch, omit_second):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    first = "Предусмотреть генератор с воздушным охлаждением"
    req = tu(1, first + "; мощность генератора 150 кВт.")
    zn = atom(1, first + "; мощность генератора 200 кВт.")
    class Model:
        def __init__(self):
            self.primary_calls = 0
        def complete_json(self, *, system_prompt, user_prompt):
            p = expand_records(json.loads(user_prompt))
            if "znp_atoms" in p:
                self.primary_calls += 1
                row = p["znp_atoms"][0]
                rid = row["candidate_ids"][0]
                links = [{"requirement_id": rid, "relation": "supports",
                          "tu_quote": first, "znp_quote": first, "confidence": .95,
                          "reasoning": "Охлаждение совпадает"}]
                checks = [{"part": 1, "status": "linked"}]
                if not omit_second:
                    links.append({"requirement_id": rid, "relation": "conflicts",
                                  "tu_quote": "мощность генератора 150 кВт",
                                  "znp_quote": "мощность генератора 200 кВт",
                                  "confidence": .95, "reasoning": "Разная мощность"})
                    checks.append({"part": 2, "status": "linked"})
                    links.append(dict(links[0]))
                return {"links": [{"atom_id": row["id"], "role": "technical",
                                   "role_reason": "Технические условия",
                                   "links": links, "part_checks": checks, "search_more": False}]}
            if "stage_jobs" in p:
                return {"results": [{"job_id": row["job_id"], "response": {
                    "covered": False, "object_consistent": True, "evidence_ids": [],
                    "reasoning": "Не все условия подтверждены",
                }} for row in p["stage_jobs"]]}
            return {"covered": False, "object_consistent": True, "evidence_ids": [],
                    "reasoning": "Не все условия подтверждены"}

    model = Model()
    result = ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False),
                           grouped_matching=True, batch_stages=True, compact_format=True,
                           promote_points=True, review_conditions=True,
                           targeted_enabled=False).verify_all([req], [zn])
    item = result.checked_requirements[0]
    details = item.validation_details
    matches = details["matches"]
    assert item.status.value == "needs_review"
    assert len(matches) == (1 if omit_second else 2)
    assert len({m["link_id"] for m in matches}) == len(matches)
    assert matches[0]["tu_quote"] == first
    if not omit_second:
        assert {m["proposed_relation"] for m in matches} == {"supports", "conflicts"}
    trace = result.trace_info["znp_atom_results"][0]
    assert [r["status"] for r in trace["condition_review"]] == [
        "linked", "unreviewed" if omit_second else "linked"]
    assert trace["condition_review_incomplete"] == omit_second
    assert details["condition_review_incomplete"] == omit_second
    assert model.primary_calls == 1
