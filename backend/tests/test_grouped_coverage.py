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
            return result(payload["obligation"])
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
        assert len(ai.calls) == 1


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
