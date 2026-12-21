"""Offline regression checks for independent stage packages and durable embeddings."""
import json
from types import SimpleNamespace

import pytest

from app.ai.embeddings import EmbeddingService
from app.ai.deepseek import DeepSeekResponseError
from app.core.config import settings
from app.requirements.checkpoints import grouped_phase, validate_phase_reply
from app.requirements.grouped_matching import build_payload
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.retrieval import RequirementRetriever
from app.requirements.stage_batching import PointContext, StageJob, encode_jobs, run_stage_jobs
from app.requirements.znp_first import ZnPFirstAgent
from test_znp_first import atom, requirement


def tu(index, text):
    item = requirement(text)
    item.id = f"tu-{index}"
    item.clause_number = f"2.4.3#{index}"
    item.section_path = "2. Оборудование / 2.4.3. Генератор"
    item.sources = [{"fragment_id": f"t{index}", "page": 1, "text": text}]
    return item


def decode(value, pool):
    if isinstance(value, dict):
        if set(value) == {"text_ref"}:
            return pool[value["text_ref"]]
        return {k: decode(v, pool) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v, pool) for v in value]
    return value


def test_point_context_includes_raw_heading_but_not_other_document():
    a, b = tu(1, "Мощность 150 МВт."), tu(2, "Частота 50 Гц.")
    def fragment(id, document, text):
        return SimpleNamespace(id=id, document_id=document, text=text,
                               page=1, position=0, section_path=a.section_path)
    fragments = {"t1": fragment("t1", "tu", a.text),
                 "heading": fragment("heading", "tu", "Генератор, номинальный режим"),
                 "foreign": fragment("foreign", "znp", "Чужой документ")}
    points = PointContext([a, b], fragments)
    context = points.context(a)
    assert context is points.context(b)
    assert {s["fragment_id"] for s in context["source_fragments"]} == {"heading", "t1", "t2"}
    retriever = RequirementRetriever([a,b], EmbeddingService(enabled=False), batch_size=1)
    zn = atom(1, a.text)
    candidates = retriever.search(zn)["candidates"]
    adjacent, allowed = retriever.matching_context(candidates, points)
    assert set(allowed) == {a.id,b.id}
    payload = build_payload([(zn,candidates,adjacent)])
    refs = payload["tu_candidates"][a.id]["point_source_ids"]
    assert any(payload["text_pool"][payload["source_pool"][r]["text_id"]] ==
               "Генератор, номинальный режим" for r in refs)
    assert not any(payload["source_pool"][r]["fragment_id"] == "heading"
                   for r in payload["tu_candidates"][a.id]["source_ids"])


def test_matching_context_does_not_promote_independent_heading_members():
    selected, sibling, independent, shared = [
        tu(i, text) for i, text in enumerate(
            ["Мощность 150 МВт.", "Частота 50 Гц.", "Защита кабелей.", "Режим генератора."], 1)]
    selected.clause_number = "2.4.3.1#1"
    sibling.clause_number = "2.4.3.1#2"
    independent.clause_number = "2.4.3.2"
    shared.clause_number = "2.4.3.3"
    shared.sources = [dict(selected.sources[0])]
    items = [selected, sibling, independent, shared]
    points = PointContext(items)
    assert len(points.context(selected)["requirements"]) == 4
    retriever = RequirementRetriever(items, EmbeddingService(enabled=False),
                                     batch_size=1, neighbor_window=0)
    zn = atom(1, selected.text)
    page, ranking = retriever.prepare(zn)
    candidates = page["candidates"]
    assert candidates[0]["requirement_id"] == selected.id
    adjacent, allowed = retriever.matching_context(candidates, points)
    assert set(allowed) == {selected.id, sibling.id, shared.id}
    payload = build_payload([(zn, candidates, adjacent)])
    assert independent.id not in payload["tu_candidates"]
    # Full governing context remains available but does not confer quote rights.
    c = payload["tu_candidates"][selected.id]
    assert any(payload["text_pool"][payload["source_pool"][sid]["text_id"]] ==
               independent.text for sid in c["point_source_ids"])
    assert not any(payload["source_pool"][sid]["fragment_id"] ==
                   independent.sources[0]["fragment_id"] for sid in c["source_ids"])
    # An omitted sibling is still available through ordinary retrieval.
    remaining = [retriever.search(zn, offset=i, ranking=ranking)["candidates"][0]
                 for i in range(1, 4)]
    assert independent.id in {r["requirement_id"] for r in remaining}


@pytest.mark.parametrize("phase", ["coverage","targeted","contradictions"])
def test_stage_envelope_deduplicates_and_retries_only_missing(phase, monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    text = "Исходное описание номинального режима генератора и его оборудования. " * 8
    a,b = tu(1,text),tu(2,text)
    points = PointContext([a,b])
    jobs = [StageJob(r.id,r,{"text":text,"link_id":"x"*80},220) for r in (a,b)]
    encoded = json.loads(encode_jobs(phase,jobs,points))
    assert list(encoded["text_pool"].values()).count(text) == 1
    assert len(encoded["tu_points"]) == 1
    assert decode(encoded["stage_jobs"][0]["data"],encoded["text_pool"]) == jobs[0].payload
    assert encoded["stage_jobs"][0]["data"]["link_id"] == "x"*80
    class Model:
        def __init__(self):
            self.calls = []
        def complete_json(self, *, system_prompt,user_prompt):
            payload = json.loads(user_prompt)
            ids = [row["job_id"] for row in payload["stage_jobs"]]
            self.calls.append(ids)
            return {"results":[{"job_id":ids[0],"response":{"value":ids[0]}}]}
    model = Model()
    ledger = TrackedRequirementsLLM(model)
    result = run_stage_jobs(phase,jobs,points,"Check separately",ledger)
    assert result == {r.id:{"value":r.id} for r in (a,b)}
    assert model.calls == [[a.id,b.id],[b.id]]
    assert ledger.attempted[phase] == 2
    assert grouped_phase(phase,json.dumps(encoded))
    validate_phase_reply(phase,{"results":[]},grouped=True)


def test_stage_truncation_splits_and_oversized_is_unresolved(monkeypatch):
    monkeypatch.setattr(settings,"deepseek_max_tokens",6000)
    monkeypatch.setattr(settings,"requirements_grouped_context_tokens",512000)
    a,b = tu(1,"Мощность"),tu(2,"Частота")
    jobs = [StageJob(r.id,r,{},200) for r in (a,b)]
    class Model:
        def __init__(self):
            self.calls = []
        def complete_json(self, *, system_prompt,user_prompt):
            ids = [r["job_id"] for r in json.loads(user_prompt)["stage_jobs"]]
            self.calls.append(ids)
            if len(ids)>1:
                raise DeepSeekResponseError("response truncated")
            return {"results":[{"job_id":ids[0],"response":{}}]}
    ai = Model()
    points = PointContext([a,b])
    assert run_stage_jobs("coverage",jobs,points,"Check",ai) == {a.id:{},b.id:{}}
    assert ai.calls == [[a.id,b.id],[a.id],[b.id]]
    monkeypatch.setattr(settings,"deepseek_max_tokens",100)
    assert run_stage_jobs("coverage",jobs,points,"Check",ai) == {a.id:None,b.id:None}
    assert len(ai.calls)==3


def test_full_pipeline_batches_separate_requirements(monkeypatch):
    monkeypatch.setattr(settings,"deepseek_max_tokens",6000)
    monkeypatch.setattr(settings,"requirements_grouped_context_tokens",512000)
    reqs = [tu(1,"Предусмотреть мощность 150 кВт."),
            tu(2,"Предусмотреть частоту 50 Гц."),
            tu(3,"Предусмотреть давление 2 МПа."),
            tu(4,"Предусмотреть температуру 100 °C.")]
    atoms = [atom(i+1,r.text) for i,r in enumerate(reqs)]
    # Force an independent audit candidate for the two supported requirements;
    # candidate generation itself is covered by its existing tests.
    def audit_candidates(req, candidates):
        return [{"atom_id":a.id,"text":a.text,"sources":a.sources,
                 "context_sources":[],"fragment_id":a.fragment_id,"page":a.page,
                 "clause_number":a.clause_number} for a in candidates[:1]]
    monkeypatch.setattr("app.requirements.znp_first.conflict_candidates",audit_candidates)
    class Model:
        def __init__(self):
            self.calls=[]
        def complete_json(self, *, system_prompt,user_prompt):
            p=json.loads(user_prompt)
            if "znp_atoms" in p:
                out=[]
                for a in p["znp_atoms"]:
                    idx=int(a["id"].split("-")[-1])
                    rid=f"tu-{idx}"
                    links=[]
                    if idx<=2:
                        links=[{"requirement_id":rid,"relation":"supports",
                                "tu_quote":p["text_pool"][p["tu_candidates"][rid]["text_id"]],
                                "znp_quote":p["text_pool"][a["text_id"]],
                                "confidence":0.95,"reasoning":"Подтверждено"}]
                    out.append({"atom_id":a["id"],"role":"technical","role_reason":"Условие",
                                "links":links,"search_more":False})
                return {"links":out}
            phase=p["phase"]
            jobs=p["stage_jobs"]
            self.calls.append((phase,len(jobs)))
            results=[]
            for row in jobs:
                data=decode(row["data"],p["text_pool"])
                if phase=="coverage":
                    reply={"covered":True,"object_consistent":True,
                           "evidence_ids":[data["evidence"][0]["link_id"]],"reasoning":"Проверено"}
                elif phase=="targeted":
                    reply={"links":[]}
                else:
                    reply={"conflicts":[],"uncertain_ids":[]}
                results.append({"job_id":row["job_id"],"response":reply})
            return {"results":results}
    ai=Model()
    ledger=TrackedRequirementsLLM(ai)
    result=ZnPFirstAgent(ai_client=ledger,embedder=EmbeddingService(enabled=False),
                         grouped_matching=True,batch_stages=True).verify_all(reqs,atoms)
    assert result.trace_info["stage_batching"] is True
    assert ("coverage",2) in ai.calls
    assert ("targeted",2) in ai.calls
    assert ("contradictions",2) in ai.calls
    assert len(result.checked_requirements)==4
    assert all(r.status.value=="needs_review" for r in result.checked_requirements[2:])


def test_embeddings_reused_after_service_recreation_and_changed_text_invalidates(tmp_path):
    calls=[]
    def provider(texts):
        calls.extend(texts)
        return [[float(len(t))]*384 for t in texts]
    service=EmbeddingService(provider=provider,model="e5-test",cache_dir=tmp_path)
    original=service.embed_documents(["один","два","один"])
    query=service.embed_query("один")
    assert calls==["passage: один","passage: два","query: один"]
    new=EmbeddingService(provider=provider,model="e5-test",cache_dir=tmp_path)
    assert new.embed_documents(["один","два","один"])==original
    assert new.embed_query("один")==query
    assert len(calls)==3
    new.embed_documents(["один изменён"])
    assert calls[-1]=="passage: один изменён"
    other=EmbeddingService(provider=provider,model="e5-other",cache_dir=tmp_path)
    other.embed_documents(["один"])
    assert len(calls)==5


def test_source_recovery_groups_by_section_without_mixing_documents(monkeypatch):
    from app.requirements.source_recovery import grouped_recovery_batches
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    def candidate(i, side, section):
        return SimpleNamespace(side=side, atom=SimpleNamespace(section_path=section),
                               payload={"fragment_id":str(i),"text":"Технический текст",
                                        "neighbors":[],"side":side})
    candidates = [candidate(i,"tu","2.1") for i in range(15)]
    candidates += [candidate(16,"tu","2.2"),candidate(17,"znp","2.1")]
    assert [len(batch) for batch in grouped_recovery_batches(candidates, by_section=True)] == [15,1,1]
    assert [len(batch) for batch in grouped_recovery_batches(candidates)] == [12,5]


def test_retrieval_reuses_exact_lexical_features(monkeypatch):
    from app.requirements import tools
    original = tools._extract_search_parameters
    calls = []
    def extract(text):
        calls.append(text)
        return original(text)
    tools._search_features.cache_clear()
    monkeypatch.setattr(tools, "_extract_search_parameters", extract)
    try:
        candidates = [atom(1, "Мощность 150 кВт"),atom(2, "Мощность 200 кВт")]
        first = tools.tool_search_znp_clauses("Мощность 150 кВт", candidates)
        second = tools.tool_search_znp_clauses("Мощность 150 кВт", candidates)
        assert first == second
        assert len(calls) == 2
    finally:
        tools._search_features.cache_clear()


def test_single_truncated_stage_retried_once_with_shorter_reasoning(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    req = tu(1, "Мощность")
    job = StageJob(req.id, req, {}, 200)
    class Model:
        calls = 0
        def complete_json(self, *, system_prompt, user_prompt):
            self.calls += 1
            if self.calls == 1:
                raise DeepSeekResponseError("response truncated")
            assert "кратчайшие" in system_prompt
            return {"results": [{"job_id": req.id, "response": {"ok": True}}]}
    ai = Model()
    assert run_stage_jobs("coverage", [job], PointContext([req]), "Check", ai) == {
        req.id: {"ok": True}}
    assert ai.calls == 2
