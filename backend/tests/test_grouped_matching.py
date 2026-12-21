"""Offline regression tests for section matching; no provider requests."""
import json
from types import SimpleNamespace

import pytest

from app.ai.deepseek import DeepSeekResponseError
from app.ai.embeddings import EmbeddingService
from app.core.config import settings
from app.requirements.grouped_matching import build_payload, fit_reason, section_groups, split_reply, technical_content
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.znp_first import ZnPFirstAgent
from test_znp_first import PositiveAI, atom, requirement


def scoped(i, section="2. Оборудование"):
    item = atom(i)
    item.clause_number = f"2.{i}"
    item.section_path = section
    return item


def row(aid, **extra):
    return {"atom_id": aid, "role": "technical", "role_reason": "Требование",
            "links": [], "search_more": False, **extra}


def test_group_boundaries_and_size():
    atoms = [scoped(i) for i in range(1, 21)]
    assert [len(g) for g in section_groups(atoms)] == [20]
    assert [len(g) for g in section_groups([scoped(1), scoped(2),
            scoped(1), scoped(2, "Приложение / 2. Оборудование")])] == [3, 1]
    assert [len(g) for g in section_groups([atom(1), atom(2)])] == [2]


def test_related_packet_merges_only_when_pending_packet_has_shared_candidates():
    from app.requirements.grouped_matching import merge_related_groups
    def block(*pairs):
        return [i for i, _ in pairs], [
            (i, [{"requirement_id": rid}], []) for i, rid in pairs]
    groups = [block((1, "a"), (2, "b"), (3, "c")), block((4, "a")), block((5, "a"))]
    result = list(merge_related_groups(groups, lambda rows: "budget" if len(rows) > 2 else None))
    assert [entries for entries, _ in result] == [[1, 2], [3], [4, 5]]
    assert [r for _, rows in result for r in rows] == [r for _, rows in groups for r in rows]


def test_nested_sections_and_tables_share_root_not_semantic_scope():
    a, b, c, d = [scoped(i) for i in range(1, 5)]
    a.section_path = "2. Оборудование / 2.1. Электрика"
    b.section_path = c.section_path = "2. Оборудование / 2.2. Комплектность"
    b.clause_number = c.clause_number = "1"  # independent table ordinals
    d.section_path = "3. Документация"
    fragments = {
        "f2": SimpleNamespace(block_type="table_row", container_id="table-1"),
        "f3": SimpleNamespace(block_type="table_row", container_id="table-2"),
    }
    groups = list(section_groups([a, b, c, d], fragments))
    assert [[item.id for item in group] for group in groups] == [
        [a.id, b.id, c.id], [d.id]]
    payload = build_payload([(a, [], []), (b, [], []), (c, [], [])], fragments)
    assert [item["table_container_ids"] for item in payload["znp_atoms"]] == [
        [], ["table-1"], ["table-2"]]
    assert payload["znp_atoms"][1]["section_path"] == b.section_path


def test_numbered_children_without_explicit_root_heading():
    atoms = [scoped(1, "2.1. Первый"), scoped(2, "2.2. Второй"),
             scoped(3, "3.1. Другой раздел")]
    atoms[-1].clause_number = "3.1"
    assert [len(g) for g in section_groups(atoms)] == [2, 1]
    assert [len(g) for g in section_groups([
        scoped(1, "2. Первый"), scoped(1, "2. Второй")])] == [1, 1]


def test_payload_deduplicates_candidates_and_sources_preserving_local_rank():
    source = {"fragment_id": "t1", "text": "150 кВт"}
    def candidate(rid):
        return {"requirement_id": rid, "clause_number": rid, "text": rid,
                "sources": [source], "context_sources": [source]}
    a, b = scoped(1), scoped(2)
    result = build_payload([(a, [candidate("a"), candidate("b")], [candidate("c")]),
                            (b, [candidate("b"), candidate("a")], [])])
    assert list(result["tu_candidates"]) == ["a", "b", "c"]
    assert result["znp_atoms"][0]["candidate_ids"] == ["a", "b"]
    assert result["znp_atoms"][1]["candidate_ids"] == ["b", "a"]
    assert result["znp_atoms"][0]["context_candidate_ids"] == ["c"]
    assert len(result["source_pool"]) == 3
    for original, encoded in zip([a, b], result["znp_atoms"]):
        assert result["text_pool"][encoded["text_id"]] == original.text
        for source_id, original_source in zip(encoded["source_ids"], original.sources):
            source = result["source_pool"][source_id]
            decoded = {k: v for k, v in source.items() if k != "text_id"}
            decoded["text"] = result["text_pool"][source["text_id"]]
            assert decoded == original_source
    assert list(result["text_pool"].values()).count(a.text) == 1
    assert TrackedRequirementsLLM.phase(json.dumps(result)) == "matching"


def test_repeated_large_sources_are_losslessly_interned(monkeypatch):
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512_000)
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    a, b = scoped(1), scoped(2)
    huge = "Параметр и условие. " * 4000
    for item in [a, b]:
        item.context_sources = [{"fragment_id": "context", "text": huge}]
    rows = [(a, [], []), (b, [], [])]
    payload = build_payload(rows)
    assert list(payload["text_pool"].values()).count(huge) == 1
    assert fit_reason(rows) is None
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 8_000)
    assert fit_reason(rows) == "context_budget"


def test_point_source_aliases_preserve_direct_permissions_and_distinct_provenance():
    a = scoped(1)
    full = {"fragment_id": "tu-f", "page": 2, "text": "Напряжение 10 кВ"}
    direct = {**full, "start_offset": 0, "end_offset": len(full["text"])}
    other_slice = {**full, "start_offset": 30, "end_offset": 30 + len(full["text"])}
    other_page = {**full, "page": 3}
    other_text = {**full, "text": "Напряжение 20 кВ"}
    other_metadata = {**full, "role": "heading"}
    candidate = {"requirement_id": "tu", "clause_number": "1.1",
                 "text": full["text"], "sources": [direct, other_slice],
                 "context_sources": [],
                 "point_sources": [full, other_page, other_text, other_metadata]}
    payload = build_payload([(a, [candidate], [])])
    c = payload["tu_candidates"]["tu"]
    pool = payload["source_pool"]
    assert len(set(c["source_ids"])) == 2
    assert c["point_source_ids"][0] == c["source_ids"][0]
    assert pool[c["source_ids"][0]]["start_offset"] == 0
    assert pool[c["source_ids"][1]]["start_offset"] == 30
    assert not set(c["point_source_ids"][1:]) & set(c["source_ids"])
    assert pool[c["point_source_ids"][1]]["page"] == 3
    assert payload["text_pool"][pool[c["point_source_ids"][2]]["text_id"]] == other_text["text"]
    assert pool[c["point_source_ids"][3]]["role"] == "heading"
    assert len([s for s in pool.values()
                if s.get("fragment_id") == "tu-f"]) == 5


def test_estimated_output_budget_not_fixed_atom_count(monkeypatch):
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512_000)
    candidate = {"requirement_id": "tu-1", "clause_number": "1", "text": "Текст"}
    rows = [(scoped(i), [candidate], []) for i in range(1, 21)]
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    assert fit_reason(rows) is None
    monkeypatch.setattr(settings, "deepseek_max_tokens", 2000)
    assert fit_reason(rows) == "output_budget"


def test_invalid_duplicate_and_missing_rows_are_not_negative_results():
    response = {"links": [row("a"), row("a"), row("b", role="metadata",
                search_more=True), row("c"), row("foreign")]}
    assert set(split_reply(response, ["a", "b", "c", "missing"])) == {"c"}


class GroupAI(PositiveAI):
    def __init__(self, *, omit=False, truncate=False, metadata=False):
        self.groups = []
        self.atomic = []
        self.omit, self.truncate, self.metadata = omit, truncate, metadata

    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        if "znp_atoms" not in payload:
            if "znp_atom" in payload:
                self.atomic.append(payload["znp_atom"]["id"])
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)
        atoms = payload["znp_atoms"]
        self.groups.append(payload)
        if self.truncate and len(atoms) > 1:
            raise DeepSeekResponseError("DeepSeek response was truncated")
        replies = []
        for i, a in enumerate(atoms):
            if self.omit and i == 1:
                continue
            if self.metadata and i == 1:
                replies.append(row(a["id"], role="metadata"))
                continue
            target = payload["tu_candidates"]["tu-1"]
            replies.append(row(a["id"], links=[{
                "requirement_id": "tu-1", "relation": "supports",
                "tu_quote": payload["text_pool"][target["text_id"]],
                "znp_quote": payload["text_pool"][a["text_id"]],
                "confidence": 0.93, "reasoning": "Цитата"}]))
        return {"links": replies}


def run(model):
    return ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False),
                        grouped_matching=True).verify_all(
                            [requirement()], [scoped(1), scoped(2)])


def test_grouped_primary_reuses_existing_validation():
    ai = GroupAI()
    result = run(ai)
    assert len(ai.groups) == 1
    assert not ai.atomic
    assert len(result.checked_requirements[0].validation_details["matches"]) == 2
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 2
    assert result.trace_info["grouped_matching"]["candidate_entries"] == 2
    assert result.trace_info["grouped_matching"]["unique_candidates"] == 1


def test_missing_group_row_retries_only_missing_atom():
    ai = GroupAI(omit=True)
    result = run(ai)
    assert not ai.atomic
    assert [[a["id"] for a in g["znp_atoms"]] for g in ai.groups] == [
        ["znp-1", "znp-2"], ["znp-2"]]
    assert result.trace_info["grouped_matching"]["atomic_retries"] == 1
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 2


def test_truncated_batch_splits_without_repeating_successful_atoms():
    ai = GroupAI(truncate=True)
    result = run(ai)
    assert [len(g["znp_atoms"]) for g in ai.groups] == [2, 1, 1]
    assert not ai.atomic
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 2


def test_metadata_remains_in_atom_diagnostics():
    ai = GroupAI(metadata=True)
    signature = atom(2, "Подпись представителя заказчика")
    signature.section_path = "2. Оборудование"
    result = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                           grouped_matching=True).verify_all(
                               [requirement()], [scoped(1), signature])
    item = result.trace_info["znp_atom_results"][1]
    assert item["model_role"] == "metadata"
    assert item["text"] == signature.text
    assert item["model_checked"]


def test_technical_metadata_is_retried_only_for_affected_atom():
    ai = GroupAI(metadata=True)
    result = run(ai)
    assert [[a["id"] for a in g["znp_atoms"]] for g in ai.groups] == [
        ["znp-1", "znp-2"], ["znp-2"]]
    assert result.trace_info["znp_atom_results"][1]["model_role"] == "technical"
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 2


@pytest.mark.parametrize("text", [
    "Состав оборудования: газовая турбина 174,4 МВт; котел-утилизатор 280 т/ч",
    "Частота генератора | Гц | 55",
    "АРВ должен быть сильного действия",
    "КПД нетто | % | ≥ 51,0",
])
def test_technical_role_guard(text):
    # Table rows may put the unit before the value.
    assert technical_content(text)


def test_service_role_guard_allows_signature_and_date():
    assert not technical_content("Подпись представителя заказчика. 07.12.2026")


def test_twenty_atoms_one_primary_request(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512_000)
    ai = GroupAI()
    atoms = [scoped(i) for i in range(1, 21)]
    # Large duplicated context used to force the old 48 KB fallback.
    for a in atoms:
        a.context_sources = [{"fragment_id": "shared", "text": "Общий контекст. " * 3000}]
    result = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                           grouped_matching=True).verify_all([requirement()], atoms)
    assert len(ai.groups) == 1
    assert len(ai.groups[0]["znp_atoms"]) == 20
    assert not ai.atomic
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 20
    assert result.trace_info["grouped_matching"]["sections"] == 1


def test_oversized_single_atom_never_uses_legacy_fallback(monkeypatch):
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 8_000)
    ai = GroupAI()
    a = scoped(1)
    a.context_sources = [{"fragment_id": "large", "text": "Контекст. " * 5000}]
    result = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                           grouped_matching=True).verify_all([requirement()], [a])
    assert not ai.groups and not ai.atomic
    assert result.trace_info["grouped_matching"]["oversized_atoms"] == 1
    assert result.trace_info["comparison_stages"]["matching"]["unreviewed"] == 1
    assert result.trace_info["znp_atom_results"][0]["outcome"] == "context_limit"


@pytest.mark.parametrize("parallelism,section_count", [
    (1, 1), (10, 1), (10, 10), (10, 11), (10, 37), (100, 37),
])
def test_grouped_full_and_partial_waves_preserve_every_atom(monkeypatch, parallelism, section_count):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512_000)
    ai = GroupAI()
    atoms = []
    for section in range(1, section_count + 1):
        for child in (1, 2):
            a = scoped(len(atoms) + 1, f"{section}. Раздел")
            a.clause_number = f"{section}.{child}"
            atoms.append(a)

    result = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                           grouped_matching=True, parallelism=parallelism).verify_all(
                               [requirement()], atoms)

    trace = result.trace_info
    assert len(ai.groups) == section_count
    assert all(len(group["znp_atoms"]) == 2 for group in ai.groups)
    assert sorted(a["id"] for group in ai.groups for a in group["znp_atoms"]) == sorted(
        a.id for a in atoms)
    assert not ai.atomic
    assert trace["grouped_matching"]["requests_planned"] == section_count
    assert trace["grouped_matching"]["atomic_retries"] == 0
    assert trace["comparison_stages"]["matching"]["checked"] == len(atoms)
    assert trace["comparison_stages"]["matching"]["unreviewed"] == 0
    assert [a["atom_id"] for a in trace["znp_atom_results"]] == [a.id for a in atoms]
    assert all(a["model_checked"] and a["validated_links"] == 1
               for a in trace["znp_atom_results"])


@pytest.mark.parametrize("parallelism", [10, 100])
def test_missing_reply_in_final_partial_wave_retries_only_missing_atom(parallelism):
    ai = GroupAI(omit=True)
    atoms = [scoped(1), scoped(2)]
    result = ZnPFirstAgent(ai_client=ai, embedder=EmbeddingService(enabled=False),
                           grouped_matching=True, parallelism=parallelism).verify_all(
                               [requirement()], atoms)
    assert [[a["id"] for a in g["znp_atoms"]] for g in ai.groups] == [
        ["znp-1", "znp-2"], ["znp-2"]]
    assert not ai.atomic
    assert result.trace_info["grouped_matching"]["atomic_retries"] == 1
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 2


def test_foreign_candidate_or_quote_retries_one_atom():
    class InvalidFirstRowAI(GroupAI):
        def complete_json(self, *, system_prompt, user_prompt):
            response = super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)
            payload = json.loads(user_prompt)
            if len(payload.get("znp_atoms", [])) > 1:
                response["links"][1]["links"][0]["znp_quote"] = "Чужая несуществующая цитата"
            return response

    ai = InvalidFirstRowAI()
    result = run(ai)
    assert [[a["id"] for a in g["znp_atoms"]] for g in ai.groups] == [
        ["znp-1", "znp-2"], ["znp-2"]]
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 2
    assert result.trace_info["grouped_matching"]["atomic_retries"] == 1

def test_source_id_only_matching_uses_literal_source_quotes():
    from app.requirements.grouped_matching import resolve_source_quotes

    req, zn = requirement(), scoped(1)
    req.sources = [{"fragment_id": "tu-source", "text": req.text}]
    candidate = {"requirement_id": req.id, "clause_number": req.clause_number,
                 "text": req.text, "sources": req.sources}
    payload = build_payload([(zn, [candidate], [])])
    a = payload["znp_atoms"][0]
    t = payload["tu_candidates"][req.id]
    proposed = {"requirement_id": req.id, "relation": "supports",
                "tu_source_id": t["source_ids"][0], "znp_source_id": a["source_ids"][0],
                "confidence": 1}
    reply = resolve_source_quotes({"links": [row(zn.id, links=[proposed])]}, payload)
    link = reply["links"][0]["links"][0]
    assert link["tu_quote"] == req.text and link["znp_quote"] == zn.text
    assert ZnPFirstAgent._validated_link(zn, req, link, 1)["relation"] == "supports"


def test_source_id_must_belong_to_the_exact_candidate_and_atom():
    from app.requirements.grouped_matching import resolve_source_quotes

    req, a, b = requirement(), scoped(1), scoped(2)
    req.sources = [{"fragment_id": "tu-source", "text": req.text}]
    candidate = {"requirement_id": req.id, "clause_number": req.clause_number,
                 "text": req.text, "sources": req.sources}
    a.context_sources = [{"fragment_id": "header", "text": "Посторонний контекст"}]
    packet = build_payload([(a, [candidate], []), (b, [], [])])
    first, second = packet["znp_atoms"]
    for invalid in (second["source_ids"][0], first["context_source_ids"][0], "unknown"):
        link = {"requirement_id": req.id, "relation": "supports",
                "tu_quote": req.text, "znp_quote": a.text, "znp_source_id": invalid}
        reply = resolve_source_quotes({"links": [row(a.id, links=[link])]}, packet)
        assert reply["links"][0]["links"][0]["znp_quote"] is None
    link = {"requirement_id": req.id, "relation": "supports",
            "tu_quote": req.text, "znp_quote": "invented",
            "znp_source_id": first["source_ids"][0]}
    resolve_source_quotes({"links": [row(a.id, links=[link])]}, packet)
    assert link["znp_quote"] is None
