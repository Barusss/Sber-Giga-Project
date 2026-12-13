"""Offline v2 format acceptance; no network or paid calls."""
import json
from uuid import UUID

from app.ai.embeddings import EmbeddingService
from app.core.config import settings
from app.requirements.checkpoints import request_fingerprint
from app.requirements.compact_payload import compact_request
from app.requirements.coverage import build_obligations, coverage_payload, validate_coverage_response
from app.requirements.grouped_matching import build_payload, encode_payload, group_prompt, prepare_group_request
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.stage_batching import PointContext, StageJob, encode_jobs, prepare_stage_request, run_stage_jobs
from app.requirements.znp_first import ZnPFirstAgent
from test_stage_batching import tu
from test_znp_first import atom


def expand_records(payload):
    pool = payload.get("record_pool", {})
    def expand(value):
        if isinstance(value, dict):
            if set(value) == {"record_ref"}:
                return expand(pool[value["record_ref"]])
            return {k: expand(v) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v) for v in value]
        return value
    return expand({k: v for k, v in payload.items() if k != "record_pool"})


def expand_text(value, pool):
    if isinstance(value, dict):
        if set(value) == {"text_ref"}:
            return pool[value["text_ref"]]
        return {k: expand_text(v, pool) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_text(v, pool) for v in value]
    return value


def test_full_point_promoted_without_changing_old_packet():
    a, b = atom(1), atom(2)
    item = {"requirement_id": "tu-1", "clause_number": "2.4.3", "text": "150 кВт",
            "sources": [{"fragment_id": "t1", "text": "150 кВт"}]}
    full = {**item, "point_sources": [{"fragment_id": "t2", "text": "Генератор, номинальный режим"}]}
    rows = [(a, [], [item]), (b, [full], [])]
    legacy = build_payload(rows)
    assert "point_source_ids" not in legacy["tu_candidates"]["tu-1"]
    fixed = build_payload(rows, promote_points=True)
    record = fixed["tu_candidates"]["tu-1"]
    assert fixed["source_pool"][record["point_source_ids"][0]]["fragment_id"] == "t2"
    assert fixed["source_pool"][record["source_ids"][0]]["fragment_id"] == "t1"
    assert legacy["znp_atoms"][0]["context_candidate_ids"] == fixed["znp_atoms"][0]["context_candidate_ids"]
    prompt, encoded, ids = prepare_group_request(rows)
    assert ids is None
    assert request_fingerprint(prompt, encoded) == request_fingerprint(group_prompt(rows), encode_payload(rows))
    prompt2, encoded2, ids2 = prepare_group_request(rows, promote_points=True, compact_format=True)
    assert request_fingerprint(prompt2, encoded2) != request_fingerprint(prompt, encoded)
    assert ids2.decode(expand_records(json.loads(encoded2))) == fixed


def test_compact_coverage_same_jobs_smaller_and_lossless():
    req = tu(1, "Требования к генератору: мощность 150 кВт, частота 50 Гц.")
    req.id = str(UUID(int=999))
    point = PointContext([req])
    evidence = []
    for i in range(1, 21):
        text = f"Генератор {i}: мощность 150 кВт, частота 50 Гц, предусмотрен номинальный режим."
        evidence.append({"link_id": f"{req.id}:{UUID(int=i)}", "clause_number": str(i),
                         "tu_quote": req.text, "quote": text, "atom_text": text,
                         "context_sources": [{"fragment_id": str(UUID(int=1000+i)),
                                              "text": text}], "warnings": []})
    obligation = build_obligations(req)[0]
    jobs = [StageJob(f"condition-{i}", req, coverage_payload(req, obligation, evidence), 220)
            for i in range(12)]
    old = encode_jobs("coverage", jobs, point)
    new, ids = prepare_stage_request("coverage", jobs, point, compact_format=True)
    restored = ids.decode(expand_records(json.loads(new)))
    assert restored == json.loads(old)
    assert "record_pool" in json.loads(new)
    assert len(new.encode("utf-8")) < len(old.encode("utf-8")) * 0.7
    assert prepare_stage_request("coverage", jobs, point, compact_format=True)[0] == new


def test_compact_ids_do_not_replace_technical_ids_or_text():
    payload = {"phase": "targeted", "stage_jobs": [
        {"job_id": "job-long-id", "data": {"atom_id": "znp-a", "object_ids": ["GT-150"],
                                           "text": "GT-150 i1"}}]}
    encoded, ids = compact_request(payload)
    data = json.loads(encoded)["stage_jobs"][0]["data"]
    assert data["atom_id"] != "znp-a"
    assert data["object_ids"] == ["GT-150"] and data["text"] == "GT-150 i1"
    assert ids.decode({"atom_id": data["atom_id"], "tu_quote": "GT-150 i1"}) == {
        "atom_id": "znp-a", "tu_quote": "GT-150 i1"}
    assert ids.decode({"evidence_ids": ["unknown-alias"]}) == {"evidence_ids": [None]}


def test_compact_stage_retries_missing_and_restores_evidence_ids(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    reqs = [tu(1, "Предусмотреть мощность 150 кВт."), tu(2, "Предусмотреть частоту 50 Гц.")]
    evidence = []
    jobs = []
    for i, req in enumerate(reqs):
        obligation = build_obligations(req)[0]
        link = {"link_id": f"evidence-{i}", "clause_number": "2.1",
                "tu_quote": req.text, "quote": req.text, "atom_text": req.text,
                "context_sources": [], "warnings": [], "scope_consistent": True}
        evidence.append((req, obligation, [link]))
        jobs.append(StageJob(obligation.id, req, coverage_payload(req, obligation, [link]), 220))

    class Model:
        def __init__(self):
            self.calls = []
        def complete_json(self, *, system_prompt, user_prompt):
            p = expand_records(json.loads(user_prompt))
            self.calls.append(len(p["stage_jobs"]))
            row = p["stage_jobs"][0]
            data = expand_text(row["data"], p["text_pool"])
            return {"results": [{"job_id": row["job_id"], "response": {
                "covered": True, "object_consistent": True, "reasoning": "Проверено",
                "evidence_ids": [data["evidence"][0]["link_id"]]}}]}

    model = Model()
    ledger = TrackedRequirementsLLM(model)
    result = run_stage_jobs("coverage", jobs, PointContext(reqs), "Check separately",
                            ledger, compact_format=True)
    assert model.calls == [2, 1]
    assert ledger.attempted["coverage"] == 2
    for req, obligation, links in evidence:
        reply = result[obligation.id]
        assert reply["evidence_ids"] == [links[0]["link_id"]]
        assert validate_coverage_response(req, obligation, links, reply)["checked"] is True
    req, obligation, links = evidence[0]
    cross = {**result[obligation.id], "evidence_ids": [evidence[1][2][0]["link_id"]]}
    assert validate_coverage_response(req, obligation, links, cross)["checked"] is False


def test_full_compact_pipeline_retains_source_validation(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    reqs = [tu(1, "Предусмотреть мощность 150 кВт."),
            tu(2, "Предусмотреть частоту 50 Гц."),
            tu(3, "Предусмотреть давление 2 МПа."),
            tu(4, "Предусмотреть температуру 100 °C.")]
    atoms = [atom(i+1, r.text) for i, r in enumerate(reqs)]
    def audit_candidates(req, candidates):
        return [{"atom_id": a.id, "text": a.text, "sources": a.sources,
                 "context_sources": [], "fragment_id": a.fragment_id, "page": a.page,
                 "clause_number": a.clause_number} for a in candidates[:1]]
    monkeypatch.setattr("app.requirements.znp_first.conflict_candidates", audit_candidates)

    class Model:
        def __init__(self):
            self.calls = []
        def complete_json(self, *, system_prompt, user_prompt):
            p = expand_records(json.loads(user_prompt))
            if "znp_atoms" in p:
                out = []
                for a in p["znp_atoms"]:
                    idx = int(a["clause_number"])
                    links = []
                    if idx <= 2:
                        rid, target = next((rid, t) for rid, t in p["tu_candidates"].items()
                                           if t["clause_number"] == f"2.4.3#{idx}")
                        links = [{"requirement_id": rid, "relation": "supports",
                                  "tu_quote": p["text_pool"][target["text_id"]],
                                  "znp_quote": p["text_pool"][a["text_id"]],
                                  "confidence": 0.95, "reasoning": "Подтверждено"}]
                    out.append({"atom_id": a["id"], "role": "technical", "role_reason": "Условие",
                                "links": links, "search_more": False})
                return {"links": out}
            phase = p["phase"]
            self.calls.append((phase, len(p["stage_jobs"])))
            results = []
            for row in p["stage_jobs"]:
                data = expand_text(row["data"], p["text_pool"])
                if phase == "coverage":
                    reply = {"covered": True, "object_consistent": True,
                             "evidence_ids": [data["evidence"][0]["link_id"]],
                             "reasoning": "Проверено"}
                elif phase == "targeted":
                    reply = {"links": []}
                else:
                    reply = {"conflicts": [], "uncertain_ids": []}
                results.append({"job_id": row["job_id"], "response": reply})
            return {"results": results}

    model = Model()
    result = ZnPFirstAgent(ai_client=TrackedRequirementsLLM(model),
                           embedder=EmbeddingService(enabled=False),
                           grouped_matching=True, batch_stages=True,
                           promote_points=True, compact_format=True).verify_all(reqs, atoms)
    assert result.trace_info["compact_format"] is True
    assert ("coverage", 2) in model.calls
    assert ("targeted", 2) in model.calls
    assert ("contradictions", 2) in model.calls
    assert len(result.checked_requirements) == 4
    for item in result.checked_requirements[:2]:
        assert item.validation_details["matches"]
        assert item.validation_details["matches"][0]["atom_id"].startswith("znp-")
    assert all(r.status.value == "needs_review" for r in result.checked_requirements[2:])


def test_fast_fit_exact_with_and_without_pooling(monkeypatch):
    from app.requirements import compact_payload as cp
    record = {"link_id": str(UUID(int=999)), "text": "Полное доказательство " * 50}
    payload = {"phase": "coverage", "stage_jobs": [
        {"job_id": str(i), "data": {"evidence": [record]}} for i in range(10)]}
    encoded, _ = cp.compact_request(payload, records=True)
    actual_size = len(encoded.encode("utf-8"))
    plain, _ = cp.compact_request(payload, records=False)
    plain_size = len(plain.encode("utf-8"))
    assert actual_size < plain_size
    original = cp.pool_records
    calls = []
    def measured(value):
        calls.append(True)
        return original(value)
    monkeypatch.setattr(cp, "pool_records", measured)
    assert cp.compact_fits(payload, plain_size)
    assert calls == []
    assert cp.compact_fits(payload, actual_size)
    assert len(calls) == 1
    assert not cp.compact_fits(payload, actual_size - 1)
    assert len(calls) == 2
    assert cp.compact_request(payload, records=True)[0] == encoded


def test_new_grouped_default_respects_explicit_opt_out(monkeypatch):
    from app.core.config import Settings
    monkeypatch.delenv("REQUIREMENTS_GROUPED_MATCHING_ENABLED", raising=False)
    default = Settings(_env_file=None)
    assert default.requirements_grouped_matching_enabled is False
    assert default.new_comparison_grouped_matching is True
    assert Settings(_env_file=None, requirements_grouped_matching_enabled=False).new_comparison_grouped_matching is False
    assert Settings(_env_file=None, requirements_grouped_matching_enabled=True).new_comparison_grouped_matching is True
