"""Regression tests for paid-LLM accounting, source quotes and stop conditions."""
import json

import pytest

from app.ai.deepseek import DeepSeekError
from app.ai.embeddings import EmbeddingService
from app.requirements.llm_tracking import (
    LLMCallLimitExceeded, TrackedRequirementsLLM,
)
from app.requirements.schemas import RequirementCategory, TURequirement, ZNPClause
from app.requirements.znp_first import ZnPFirstAgent


def req():
    value = "1.1. Для КЛ-1 предусмотреть напряжение 10 кВ."
    return TURequirement(
        id="tu1", clause_number="1.1", category=RequirementCategory.voltage,
        text=value, fragment_id="t1", fragment_text=value,
        sources=[{"fragment_id": "t1", "text": value, "page": 1}],
    )


def atom(i):
    value = f"2.{i}. Для КЛ-1 предусмотреть напряжение 10 кВ."
    return ZNPClause(
        id=f"a{i}", clause_number=f"2.{i}", text=value,
        fragment_id=f"z{i}", fragment_text=value,
        sources=[{"fragment_id": f"z{i}", "text": value, "page": 2}],
    )


class Model:
    def __init__(self):
        self.calls = 0

    def complete_json(self, *, system_prompt, user_prompt):
        self.calls += 1
        payload = json.loads(user_prompt)
        if "obligation" in payload:
            return {
                "covered": True, "object_consistent": True,
                "evidence_ids": [item["link_id"] for item in payload["evidence"][:1]],
                "reasoning": "Совпадают объект и параметр",
            }
        if "candidates" in payload and "requirement" in payload:
            return {"conflicts": [], "uncertain_ids": []}
        if "znp_candidates" in payload:
            return {"links": []}
        candidate = payload["tu_candidates"][0]
        unit = payload["znp_atom"]
        assert unit["source_fragments"]
        assert candidate["source_fragments"]
        return {"links": [{
            "requirement_id": candidate["requirement_id"],
            "relation": "supports",
            "tu_quote": "напряжение 10 кВ",
            "znp_quote": "напряжение 10 кВ",
            "confidence": 0.92,
            "reasoning": "Исходные фрагменты совпадают",
        }], "search_more": False}


def agent(model):
    return ZnPFirstAgent(ai_client=model, embedder=EmbeddingService(enabled=False))


def test_full_pair_phase_budget_does_not_stop_at_small_document_defaults():
    class Counted:
        def complete_json(self, **kwargs):
            return {}

    ledger = TrackedRequirementsLLM(Counted(), max_calls=25000)
    ledger.configure_full_run_limits(
        atom_count=320, obligation_count=328,
        requirement_count=176, matching_batches=5,
    )
    for _ in range(121):
        ledger.complete_json(system_prompt="", user_prompt='{"znp_atom":{},"tu_candidates":[]}')
    for _ in range(66):
        ledger.complete_json(system_prompt="", user_prompt='{"obligation":{}}')

    assert ledger.attempted["matching"] == 121
    assert ledger.attempted["coverage"] == 66
    assert ledger.phase_limits["matching"] is None
    assert ledger.phase_limits["coverage"] is None
    assert ledger.phase_limits["contradictions"] is None
    assert ledger.phase_limits["targeted"] is None
    for _ in range(36):
        ledger.complete_json(system_prompt="", user_prompt='{"phase":"targeted","tu_requirement":{},"znp_candidates":[]}')
    assert ledger.attempted["targeted"] == 36
    assert not ledger.phase_exhausted("targeted")


def test_late_provider_failure_does_not_relabel_successful_analysis_as_local():
    class FailsSecond(Model):
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_atom" in payload and self.calls >= 1:
                raise DeepSeekError("DeepSeek request timed out.")
            return super().complete_json(
                system_prompt=system_prompt, user_prompt=user_prompt,
            )

    result = agent(FailsSecond()).verify_all([req()], [atom(1), atom(2)])
    check = result.checked_requirements[0]
    assert check.method == "llm"
    assert check.status.value == "needs_review"
    assert result.trace_info["ai_evaluated_requirements"] == 1
    assert result.trace_info["validated_links"] == 1
    assert result.trace_info["degraded"] is True


def test_unchecked_coverage_marks_full_comparison_degraded():
    class CoverageFails(Model):
        def complete_json(self, *, system_prompt, user_prompt):
            if "obligation" in json.loads(user_prompt):
                raise DeepSeekError("DeepSeek request timed out.")
            return super().complete_json(
                system_prompt=system_prompt, user_prompt=user_prompt,
            )

    result = agent(CoverageFails()).verify_all([req()], [atom(1)])

    assert result.trace_info["comparison_stages"]["coverage"]["unreviewed"] == 1
    assert result.trace_info["degraded"] is True


def test_valid_model_no_links_is_not_fallback_or_positive():
    class Empty(Model):
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_atom" in payload:
                return {"links": [], "search_more": False}
            return super().complete_json(
                system_prompt=system_prompt, user_prompt=user_prompt,
            )

    result = agent(Empty()).verify_all([req()], [atom(1)])
    check = result.checked_requirements[0]
    assert check.method == "llm"
    assert check.status.value == "needs_review"
    assert result.trace_info["validated_links"] == 0
    assert result.trace_info["ai_evaluated_requirements"] == 1


def test_short_quote_from_original_source_passes_for_composed_atom():
    source = "2.1. Для КЛ-1 предусмотреть алюминиевый кабель на напряжение 10 кВ."
    constructed = "2.1. Для КЛ-1 предусмотреть\nнапряжение 10 кВ"
    clause = ZNPClause(
        id="a1", clause_number="2.1", text=constructed,
        fragment_id="z1", fragment_text=source,
        sources=[{"fragment_id": "z1", "text": source, "page": 2}],
    )
    result = agent(Model()).verify_all([req()], [clause])
    assert result.trace_info["validated_links"] == 1
    assert result.checked_requirements[0].method == "llm"


def test_repeated_nonexistent_quotes_do_not_disable_later_stages():
    class Invented(Model):
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "znp_atom" in payload:
                self.calls += 1
                candidate = payload["tu_candidates"][0]
                return {"links": [{
                    "requirement_id": candidate["requirement_id"],
                    "relation": "supports",
                    "tu_quote": "напряжение 10 кВ",
                    "znp_quote": "Выдуманная цитата 10 кВ",
                    "confidence": 1.0,
                }], "search_more": False}
            return super().complete_json(
                system_prompt=system_prompt, user_prompt=user_prompt,
            )

    ai = Invented()
    result = agent(ai).verify_all([req()], [atom(i) for i in range(1, 40)])
    assert result.trace_info["stopped_due_to_invalid_evidence"] is False
    assert result.trace_info["comparison_stages"]["matching"]["checked"] == 39
    assert result.trace_info["validated_links"] == 0
    assert result.trace_info["rejected_links"]["znp_quote_not_in_atom"] == 39
    assert result.checked_requirements[0].status.value == "needs_review"


def test_budget_shared_across_phases_and_does_not_call_model_when_exhausted():
    class Echo:
        calls = 0

        def complete_json(self, **kwargs):
            self.calls += 1
            return {"ok": True}

    underlying = Echo()
    ledger = TrackedRequirementsLLM(
        underlying, max_calls=2, atomization_limit=1, targeted_limit=0,
    )
    assert ledger.complete_json(
        system_prompt="test", user_prompt='{"clause_text":"x"}'
    ) == {"ok": True}
    assert ledger.complete_json(
        system_prompt="test",
        user_prompt='{"znp_atom":{"text":"x"},"phase":"primary"}',
    ) == {"ok": True}
    with pytest.raises(LLMCallLimitExceeded):
        ledger.complete_json(
            system_prompt="test", user_prompt='{"clause_text":"y"}',
        )
    assert underlying.calls == 2
    assert ledger.trace()["model_calls_total"] == 2
    assert ledger.trace()["limit_reached"]


def test_targeted_phase_limit_does_not_spend_additional_calls():
    class Echo:
        calls = 0

        def complete_json(self, **kwargs):
            self.calls += 1
            return {"links": []}

    underlying = Echo()
    ledger = TrackedRequirementsLLM(
        underlying, max_calls=5, atomization_limit=0, targeted_limit=1,
    )
    payload = '{"phase":"targeted","znp_atom":{"id":"x"}}'
    ledger.complete_json(system_prompt="test", user_prompt=payload)
    with pytest.raises(LLMCallLimitExceeded) as exc:
        ledger.complete_json(system_prompt="test", user_prompt=payload)
    assert exc.value.scope == "phase"
    assert underlying.calls == 1


def test_targeted_conflict_does_not_repeat_unchanged_coverage():
    class ConflictOnly(Model):
        def __init__(self):
            super().__init__()
            self.coverage_calls = 0

        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "obligation" in payload:
                self.coverage_calls += 1
                return {"covered": False, "object_consistent": True,
                        "evidence_ids": [], "reasoning": "partial"}
            if "znp_atom" in payload and payload["znp_atom"]["id"] == "a2":
                return {"links": [], "search_more": False}
            if "znp_candidates" in payload:
                return {"links": [{"atom_id": "a2", "relation": "conflicts",
                    "tu_quote": "напряжение 10 кВ", "znp_quote": "напряжение 20 кВ",
                    "confidence": 0.9, "reasoning": "conflict"}]}
            return super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)

    model = ConflictOnly()
    second = atom(2)
    second.text = second.text.replace("10", "20")
    second.fragment_text = second.text
    second.sources[0]["text"] = second.text
    result = agent(model).verify_all([req()], [atom(1), second])
    assert result.trace_info["comparison_stages"]["targeted"]["validated_links"] == 1
    assert model.coverage_calls == 1
    assert result.checked_requirements[0].status.value == "needs_review"


@pytest.mark.parametrize("bad_first", [True, False])
def test_invalid_proposals_do_not_poison_valid_rows_or_coverage(bad_first):
    class Mixed(Model):
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            response = super().complete_json(system_prompt=system_prompt, user_prompt=user_prompt)
            if "znp_atom" in payload and payload["znp_atom"]["id"] == "a1":
                response["links"] = [
                    {**response["links"][0], "znp_quote": f"Invented {i}"}
                    for i in range(21)
                ]
            return response

    rows = [atom(1), atom(2)]
    if not bad_first:
        rows.reverse()
    result = agent(Mixed()).verify_all([req()], rows)
    assert result.trace_info["validated_links"] == 1
    assert result.trace_info["rejected_links"]["znp_quote_not_in_atom"] == 21
    assert result.trace_info["comparison_stages"]["coverage"]["checked"] == 1
    assert result.trace_info["comparison_stages"]["coverage"]["fulfilled"] == 1
    assert not result.trace_info["stopped_due_to_invalid_evidence"]

@pytest.mark.parametrize("bad", [
    {"conflicts": [{"atom_id": "foreign"}], "uncertain_ids": ["foreign"]},
    {"conflicts": [], "uncertain_ids": [[]]},
    {"conflicts": [], "uncertain_ids": ["a1", "a1"]},
    {"conflicts": [{"atom_id": "a1"}], "uncertain_ids": ["a1"]},
])
def test_invalid_audit_dispositions_never_clear_candidate(monkeypatch, bad):
    class Unknown(Model):
        def complete_json(self, **kwargs):
            payload = json.loads(kwargs["user_prompt"])
            if "candidates" in payload and "requirement" in payload:
                return bad
            return super().complete_json(**kwargs)

    monkeypatch.setattr("app.requirements.znp_first.conflict_candidates",
                        lambda r, atoms: [{"atom_id": a.id, "text": a.text,
                                           "clause_number": a.clause_number} for a in atoms])
    result = agent(Unknown()).verify_all([req()], [atom(1)])
    assert result.checked_requirements[0].status.value != "fulfilled"
    audit = result.trace_info["comparison_stages"]["contradictions"]
    assert audit["checked"] == 0 and audit["unreviewed"] == 1 and audit["failed"]


def test_rejected_conflict_is_audited_against_original_source():
    class Mixed(Model):
        audited = None
        def complete_json(self, **kwargs):
            payload = json.loads(kwargs["user_prompt"])
            reply = super().complete_json(**kwargs)
            if "znp_atom" in payload and payload["znp_atom"]["id"] == "a2":
                reply["links"][0].update(relation="conflicts", znp_quote="invalid")
            if "candidates" in payload and "requirement" in payload:
                self.audited = payload["candidates"]
                return {"conflicts": [], "uncertain_ids": ["a2"]}
            return reply

    model = Mixed()
    result = agent(model).verify_all([req()], [atom(1), atom(2)])
    assert result.trace_info["rejected_links"]["znp_quote_not_in_atom"] == 1
    assert model.audited and model.audited[0]["atom_id"] == "a2"
    assert model.audited[0]["text"] == atom(2).text
    item = result.checked_requirements[0]
    assert item.status.value == "needs_review"
    assert item.validation_details["contradiction_audit"]["signaled_atom_ids"] == ["a2"]


@pytest.mark.parametrize("count", [8, 9, 10, 11, 17])
def test_audit_visits_every_candidate_under_global_budget(monkeypatch, count):
    class AuditAll(Model):
        def complete_json(self, **kwargs):
            payload = json.loads(kwargs["user_prompt"])
            if "candidates" in payload and "requirement" in payload:
                return {"conflicts": [], "uncertain_ids": []}
            return super().complete_json(**kwargs)

    monkeypatch.setattr("app.requirements.znp_first.conflict_candidates",
                        lambda r, atoms: [{"atom_id": a.id, "text": a.text,
                                           "clause_number": a.clause_number} for a in atoms])
    result = agent(AuditAll()).verify_all([req()], [atom(i) for i in range(1, count + 1)])
    audit = result.checked_requirements[0].validation_details["contradiction_audit"]
    assert audit["candidates_checked"] == count
    assert set(audit["checked_atom_ids"]) == {f"a{i}" for i in range(1, count + 1)}
    assert audit["remaining_atom_ids"] == []
    assert audit["complete"]
