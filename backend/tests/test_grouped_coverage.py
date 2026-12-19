"""Grouped coverage and conservative manual-review regressions, entirely offline."""
import json
from types import SimpleNamespace

from app.ai.embeddings import EmbeddingService
from app.core.config import settings
from app.requirements.budget_planning import plan_full_run
from app.requirements.coverage import (
    TUObligation, assess_coverage, assess_grouped_coverage, grouped_coverage_payload,
)
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.znp_first import ZnPFirstAgent
from test_znp_first import atom, requirement, PositiveAI


def case():
    req = requirement("Предусмотреть мощность 150 кВт и частоту 50 Гц.")
    obligations = [
        TUObligation("power", req.id, "мощность 150 кВт", "мощность 150 кВт",
                     req.text, req.text, ()),
        TUObligation("frequency", req.id, "частоту 50 Гц", "частоту 50 Гц",
                     req.text, req.text, ()),
    ]
    evidence = [{
        "link_id": "e1", "clause_number": "2.1",
        "tu_quote": req.text, "quote": req.text, "atom_text": req.text,
        "context_sources": [], "warnings": [], "scope_consistent": True,
    }]
    return req, obligations, evidence


class CoverageAI:
    def __init__(self, mode="normal"):
        self.calls = []
        self.mode = mode

    def complete_json(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        self.calls.append(payload)
        def result(o):
            return {"obligation_id": o["id"], "covered": True, "object_consistent": True,
                    "evidence_ids": ["e1"], "reasoning": "Проверено"}
        if "obligation" in payload:
            row = result(payload["obligation"])
            if self.mode == "foreign":
                row["evidence_ids"] = ["foreign"]
            return row
        rows = [result(o) for o in payload["obligations"]]
        if self.mode == "missing":
            rows = rows[:1]
        elif self.mode == "duplicate":
            rows.append(rows[0])
        elif self.mode == "foreign":
            rows[1]["evidence_ids"] = ["foreign"]
        return {"results": rows}


def test_grouped_coverage_preserves_gate_and_saves_calls(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    req, obligations, evidence = case()
    old, new = CoverageAI(), CoverageAI()
    expected = [assess_coverage(req, o, evidence, old) for o in obligations]
    ledger = TrackedRequirementsLLM(new)
    actual = assess_grouped_coverage(req, obligations, evidence, ledger)
    assert actual == expected
    assert len(old.calls) == 2 and len(new.calls) == 1
    assert ledger.attempted["coverage"] == 1
    payload = new.calls[0]
    assert len(payload["evidence"]) == 1
    assert all(o["context"] == "tu_requirement.text" for o in payload["obligations"])
    assert len(json.dumps(payload, ensure_ascii=False)) < sum(
        len(json.dumps(p, ensure_ascii=False)) for p in old.calls)


def test_missing_duplicate_and_foreign_results_are_not_accepted(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    req, obligations, evidence = case()
    for mode, affected in [("missing", 1), ("duplicate", 0), ("foreign", 1)]:
        ai = CoverageAI(mode)
        results = assess_grouped_coverage(req, obligations, evidence, ai)
        assert [r["obligation_id"] for r in results] == [o.id for o in obligations]
        assert results[affected]["status"] == "needs_review"
        assert results[affected]["checked"] is False
        assert len(ai.calls) == (2 if mode == "foreign" else 1)


def test_no_evidence_means_no_paid_coverage_call():
    req, obligations, _ = case()
    ai = CoverageAI()
    results = assess_grouped_coverage(req, obligations, [], ai)
    assert not ai.calls
    assert all(r["status"] == "uncovered" for r in results)


def test_context_overflow_leaves_original_conditions_for_review(monkeypatch):
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 8000)
    req, obligations, evidence = case()
    evidence[0]["atom_text"] += " Контекст." * 3000
    ai = CoverageAI()
    results = assess_grouped_coverage(req, obligations, evidence, ai)
    assert not ai.calls
    assert [r["text"] for r in results] == [o.text for o in obligations]
    assert all(r["status"] == "needs_review" and not r["checked"] for r in results)


def test_budget_uses_group_count_without_increasing_cap():
    kwargs = dict(tu_clauses=[SimpleNamespace(clause_number="1", text="Мощность 150 кВт")],
                  znp_source_atoms=355, atomization_eligible=0, max_calls=250,
                  atomization_limit=40, targeted_limit=35, matching_batches=5)
    assert plan_full_run(**kwargs).blockers
    grouped = plan_full_run(**kwargs, grouped_matching_baseline=37)
    assert grouped.first_pass_baseline == 37
    assert grouped.max_calls == 250
    assert not grouped.blockers


def test_semantically_disputed_but_literal_quotes_are_available_to_engineer():
    req = requirement("Предусмотреть адрес организации ООО «Тест».")
    zn = atom(1, "ООО «Тест»")
    proposal = {"relation": "supports", "tu_quote": req.text,
                "znp_quote": zn.text, "reasoning": "Та же организация"}
    manual = []
    assert ZnPFirstAgent._validated_link(zn, req, proposal, 1.0, review_only=manual) is None
    assert len(manual) == 1
    assert manual[0]["tu_quote"] == req.text
    assert manual[0]["quote"] == zn.text
    assert manual[0]["review_only"] is True
    assert manual[0]["review_reason"] == "insufficient_obligation_evidence"
    manual.clear()
    proposal["znp_quote"] = "ООО «Выдумка»"
    assert ZnPFirstAgent._validated_link(zn, req, proposal, 1.0, review_only=manual) is None
    assert manual == []


def test_grouped_checkpoint_envelope_is_compatible_with_partial_results():
    from app.requirements.checkpoints import grouped_phase, validate_phase_reply

    assert grouped_phase("coverage", '{"phase":"coverage","obligations":[]}')
    assert grouped_phase("source_recovery", '{"phase":"source_recovery","targets":[]}')
    validate_phase_reply("coverage", {"results": []}, grouped=True)
    validate_phase_reply("source_recovery", {"results": []}, grouped=True)
    # Legacy single-row checkpoint validation is unchanged.
    import pytest
    with pytest.raises(ValueError):
        validate_phase_reply("coverage", {"results": []})
    with pytest.raises(ValueError):
        validate_phase_reply("coverage", {}, grouped=True)


def test_grouped_source_roles_reuse_neighbors_and_leave_missing_for_review(monkeypatch):
    from app.requirements.source_recovery import (
        grouped_recovery_batches, grouped_recovery_payload, review_grouped_candidates,
    )
    monkeypatch.setattr(settings, "deepseek_max_tokens", 6000)
    monkeypatch.setattr(settings, "requirements_grouped_context_tokens", 512000)
    def candidate(fid, text):
        return SimpleNamespace(fragment_id=fid, atom=SimpleNamespace(text=text),
                               payload={"phase": "source_recovery", "side": "znp",
                                        "fragment_id": fid, "text": text,
                                        "neighbors": [{"fragment_id": "context", "text": "Раздел"}]})
    candidates = [candidate("technical", "Мощность 150 кВт"),
                  candidate("signature", "Подпись представителя"),
                  candidate("missing", "Другой текст")]
    batches = grouped_recovery_batches(candidates)
    assert len(batches) == 1
    assert len(grouped_recovery_payload(batches[0])["neighbor_pool"]) == 1

    class Model:
        calls = 0

        def complete_json(self, *, system_prompt, user_prompt):
            self.calls += 1
            return {"results": [
                {"fragment_id": "technical", "role": "metadata"},
                {"fragment_id": "signature", "role": "metadata"},
                {"fragment_id": "foreign", "role": "technical"},
            ]}

    ai = Model()
    ledger = TrackedRequirementsLLM(ai, source_recovery_limit=1)
    roles = review_grouped_candidates(batches, ledger, parallelism=10)
    assert roles == {"technical": "uncertain", "signature": "metadata"}
    assert ai.calls == 1
    assert ledger.attempted["source_recovery"] == 1


def test_grouped_pipeline_keeps_search_leads_when_model_finds_no_match():
    req = requirement("Предусмотреть мощность 150 кВт.")
    zn = atom(1, "Предусмотрена мощность 150 кВт.")

    class NoMatch:
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_atoms" in payload:
                return {"links": [{"atom_id": a["id"], "role": "technical",
                                  "role_reason": "Технический текст",
                                  "search_more": False, "links": []}
                                 for a in payload["znp_atoms"]]}
            return {"links": []}

    result = ZnPFirstAgent(ai_client=NoMatch(), embedder=EmbeddingService(enabled=False),
                           grouped_matching=True, targeted_enabled=False).verify_all([req], [zn])
    item = result.checked_requirements[0]
    assert item.status.value == "needs_review"
    assert item.validation_details["matches"] == []
    leads = item.validation_details["manual_candidates"]
    assert len(leads) == 1
    assert leads[0]["atom_id"] == zn.id
    assert leads[0]["text"] == zn.text
    assert leads[0]["fragment_id"] == zn.fragment_id


def test_budget_plan_does_not_warn_about_disabled_targeted_cap():
    plan = plan_full_run(
        tu_clauses=[SimpleNamespace(clause_number="1", text="Мощность 150 кВт")],
        znp_source_atoms=355, atomization_eligible=0, max_calls=250,
        atomization_limit=40, targeted_limit=None, matching_batches=5,
        grouped_matching_baseline=37,
    )
    assert plan.targeted_limit is None
    assert not any(w.startswith("targeted_cap") for w in plan.warnings)
    assert not plan.blockers


def test_coverage_reports_model_and_parameter_rejections():
    from app.requirements.coverage import validate_coverage_response
    req, obligations, evidence = case()
    result = validate_coverage_response(req, obligations[0], evidence, {
        "covered": False, "object_consistent": True, "evidence_ids": ["e1"],
    })
    assert result["status"] == "needs_review"
    assert "model_rejected" in result["blocking_reasons"]


def test_obligation_evidence_prioritizes_own_quote():
    from app.requirements.coverage import obligation_evidence, build_obligations
    from types import SimpleNamespace
    req = SimpleNamespace(id="t", text="Мощность 150 кВт.", sources=[], warnings=[], context_sources=[])
    obligation = build_obligations(req)[0]
    links = [{"link_id": "other", "tu_quote": "Напряжение 10 кВ", "search_score": 1},
             {"link_id": "own", "tu_quote": "Мощность 150 кВт.", "search_score": 0}]
    assert obligation_evidence(obligation, links, 1)[0]["link_id"] == "own"


def test_invalid_evidence_retry_is_bounded():
    from app.requirements.coverage import retry_invalid_coverage, build_obligations
    from types import SimpleNamespace
    req = SimpleNamespace(id="t", text="Мощность 150 кВт.", sources=[], warnings=[], context_sources=[])
    ob = build_obligations(req)[0]
    class AI:
        calls = 0
        def complete_json(self, **kwargs):
            self.calls += 1
            return {"covered": True, "object_consistent": True, "evidence_ids": ["foreign"]}
    ai = AI()
    result = retry_invalid_coverage(req, ob, [], {"evidence_ids": ["foreign"]}, ai)
    assert ai.calls == 0 and not result["checked"]


def test_grouped_payload_gives_each_condition_its_allowed_ids():
    req, obligations, evidence = case()
    links = [{**evidence[0], 'link_id': 'a', 'tu_quote': obligations[0].text},
             {**evidence[0], 'link_id': 'b', 'tu_quote': obligations[1].text}]
    payload = grouped_coverage_payload(req, obligations, links, max_evidence=1)
    assert {e['link_id'] for e in payload['evidence']} == {'a', 'b'}
    assert [o['allowed_evidence_ids'] for o in payload['obligations']] == [['a'], ['b']]
    from app.requirements.compact_payload import LocalIds
    ids = LocalIds()
    encoded = ids.encode(payload)
    assert ids.decode(encoded) == payload


def test_clean_subset_requires_new_positive_decision():
    from app.requirements.coverage import retry_invalid_coverage
    req, obligations, evidence = case()
    good = evidence[0]
    bad = {**good, "link_id": "bad", "warnings": ["table_structure_unverified"]}
    class Model:
        calls = 0
        def complete_json(self, *, system_prompt, user_prompt):
            self.calls += 1
            payload = json.loads(user_prompt)
            assert [e["link_id"] for e in payload["evidence"]] == [good["link_id"]]
            return {"covered": True, "object_consistent": True, "reasoning": "Проверено",
                    "evidence_ids": [good["link_id"]]}
    model = Model()
    result = retry_invalid_coverage(req, obligations[0], [good, bad],
        {"covered": True, "object_consistent": True, "reasoning": "Проверено",
         "evidence_ids": [good["link_id"], "bad"]}, model)
    assert model.calls == 1
    assert result["status"] == "fulfilled"
