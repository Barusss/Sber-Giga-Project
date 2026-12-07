"""Offline regression tests for section matching; no provider requests."""
import json

from app.ai.deepseek import DeepSeekResponseError
from app.ai.embeddings import EmbeddingService
from app.requirements.grouped_matching import build_payload, section_groups, split_reply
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
    atoms = [scoped(i) for i in range(1, 11)]
    assert [len(g) for g in section_groups(atoms)] == [8, 2]
    assert [len(g) for g in section_groups([scoped(1), scoped(2),
            scoped(1), scoped(2, "Приложение / 2. Оборудование")])] == [2, 1, 1]
    unknown = atom(1)
    assert [len(g) for g in section_groups([unknown, atom(2)])] == [1, 1]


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
    assert TrackedRequirementsLLM.phase(json.dumps(result)) == "matching"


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
                "tu_quote": target["text"], "znp_quote": a["text"],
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
    assert ai.atomic == ["znp-2"]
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
    result = run(ai)
    item = result.trace_info["znp_atom_results"][1]
    assert item["model_role"] == "metadata"
    assert item["text"] == scoped(2).text
    assert item["model_checked"]
