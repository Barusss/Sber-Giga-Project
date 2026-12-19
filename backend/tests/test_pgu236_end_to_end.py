"""Replayed semantic decisions through the actual matching and coverage transport."""
import json
import pytest

from app.ai.embeddings import EmbeddingService
from app.requirements.znp_first import ZnPFirstAgent
from test_znp_first import requirement, atom
from test_compact_payload import expand_records, expand_text


class Model:
    def decision(self, p):
        if "obligation" in p:
            return dict(covered=True, object_consistent=True, reasoning="Проверено",
                        evidence_ids=[e["link_id"] for e in p["evidence"][:1]])
        if "znp_candidates" in p:
            return {"links": []}
        if "candidates" in p:
            return {"conflicts": [], "uncertain_ids": []}
        if "obligations" in p:
            return {"results": [
                dict(obligation_id=o["id"], covered=True, object_consistent=True,
                     reasoning="Проверено", evidence_ids=o["allowed_evidence_ids"][:1])
                for o in p["obligations"]]}
        z = p["znp_atom"]
        return {"links": [dict(requirement_id=t["requirement_id"], relation="supports",
                                tu_quote=t["text"], znp_quote=z["text"],
                                confidence=.95, reasoning="Проверено")
                          for t in p["tu_candidates"]], "search_more": False}

    def complete_json(self, *, system_prompt, user_prompt):
        p = expand_records(json.loads(user_prompt))
        if "stage_jobs" in p:
            return {"results": [{"job_id": row["job_id"], "response":
                     self.decision(expand_text(row["data"], p["text_pool"]))}
                     for row in p["stage_jobs"]]}
        if "znp_atoms" in p:
            return {"links": [dict(atom_id=a["id"], role="technical", role_reason="Условие",
                search_more=False, links=[dict(requirement_id=rid, relation="supports",
                    tu_quote=p["text_pool"][t["text_id"]],
                    znp_quote=p["text_pool"][a["text_id"]], confidence=.95, reasoning="Проверено")
                    for rid,t in p["tu_candidates"].items()])
                for a in p["znp_atoms"]]}
        return self.decision(p)


@pytest.mark.parametrize("grouped,batch,compact", [(False,False,False),(True,False,False),
                                                   (True,True,False),(True,True,True)])
@pytest.mark.parametrize("parallelism", [1,10])
@pytest.mark.parametrize("stated,expected", [("СОПТ 220 В.", "fulfilled"),
                                             ("СОПТ 110 В.", "needs_review")])
def test_consistent_scalar_gate_in_comparison_modes(grouped,batch,compact,parallelism,stated,expected):
    result = ZnPFirstAgent(ai_client=Model(), embedder=EmbeddingService(enabled=False),
                          grouped_matching=grouped, batch_stages=batch,
                          compact_format=compact, parallelism=parallelism,
                          promote_points=batch).verify_all(
                              [requirement("СОПТ 220 В.")], [atom(1,stated)])
    assert result.checked_requirements[0].status.value == expected


@pytest.mark.parametrize("limit,expected", [(20, 22), (1, 12)])
def test_twenty_two_conditions_get_targeted_decisions_with_real_search(limit, expected):
    from app.requirements.coverage import build_obligations
    from app.requirements.llm_tracking import TrackedRequirementsLLM
    names = ["молниезащита", "заземление", "вентиляция", "водоотведение", "освещение",
             "телеметрия", "сигнализация", "изоляция", "теплозащита", "автоматика",
             "дренаж", "резервирование", "фильтрация", "охлаждение", "обогрев",
             "гидроизоляция", "видеонаблюдение", "ограждение", "шумоизоляция",
             "громоотвод", "маркировка", "диспетчеризация"]
    req = requirement("Предусмотреть:\n" + "\n".join(f"- {name};" for name in names))
    obligations = build_obligations(req)
    assert len(obligations) == 22
    class NoEvidence:
        def complete_json(self, *, system_prompt, user_prompt):
            p = json.loads(user_prompt)
            if "znp_candidates" in p:
                return {"links": [], "no_links": [
                    {"atom_id": c["atom_id"], "obligation_id": oid}
                    for c in p["znp_candidates"] for oid in c.get("obligation_ids", [])]}
            return {"links": [], "search_more": False}
    ledger = TrackedRequirementsLLM(NoEvidence(), max_calls=100, targeted_limit=limit)
    result = ZnPFirstAgent(ai_client=ledger, embedder=EmbeddingService(enabled=False),
                           batch_size=6, max_batches=1).verify_all(
                               [req], [atom(i+1, name) for i,name in enumerate(names)])
    diagnostics = result.checked_requirements[0].validation_details["targeted_diagnostics"]
    judged = {row["obligation_id"] for row in diagnostics["pairs"] if row["status"] == "judged"}
    assert len(judged) == expected
    assert set(diagnostics["deferred_obligation_ids"]) == {o.id for o in obligations} - judged
    assert ledger.attempted["targeted"] <= limit
