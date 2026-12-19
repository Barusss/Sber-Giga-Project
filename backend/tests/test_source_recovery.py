import json
from threading import Barrier

from app.core.models import Fragment
from app.requirements.source_coverage import source_coverage_ledger, apply_source_coverage_guard
from app.requirements.source_recovery import source_candidates, planned_candidates, review_candidates
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.schemas import (
    CheckRequirementsResponse, RequirementCategory, RequirementCheckItem,
    RequirementStatus, TURequirement,
)


def fragment(index, text):
    return Fragment(id=f"f{index}", document_id="doc", page=1, position=index,
                    text=text, block_type="paragraph")


def test_review_parallel_and_exact_source_no_generated_text():
    fragments = [fragment(i, f"Условие {i}: не более 110 кВ.") for i in range(4)]
    ledger = source_coverage_ledger(fragments, [])
    candidates = source_candidates(fragments, ledger, side="znp")
    barrier = Barrier(4, timeout=5)

    class Model:
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            barrier.wait()
            return {"fragment_id": payload["fragment_id"], "role": "technical",
                    "text": "Вымышленное значение 220 кВ"}

    model = TrackedRequirementsLLM(Model(), max_calls=4, source_recovery_limit=4)
    roles = review_candidates(planned_candidates(candidates, 4), model, parallelism=4)
    assert roles == {f.id: "technical" for f in fragments}
    assert model.trace()["attempted_by_phase"] == {"source_recovery": 4}
    for candidate, source in zip(candidates, fragments):
        assert candidate.atom.text == source.text
        assert candidate.atom.sources[0].text == source.text
        assert "context_scope_requires_review" in candidate.atom.warnings


def test_unknown_or_oversized_is_preserved_and_not_auto_reviewed():
    fragments = [fragment(1, "Неизвестный контекст"), fragment(2, "а" * 10001)]
    ledger = source_coverage_ledger(fragments, [])
    candidates = source_candidates(fragments, ledger, side="znp")
    assert len(candidates) == 2
    assert len(planned_candidates(candidates, 100)) == 1
    assert candidates[1].atom.text == fragments[1].text

    class Model:
        def complete_json(self, **kwargs):
            return {"fragment_id": "wrong", "role": "metadata"}

    assert review_candidates(planned_candidates(candidates, 100), Model(), parallelism=1) == {"f1": "uncertain"}


def test_only_fully_reviewed_roles_allow_local_verdict_not_document_completeness():
    fragments = [fragment(1, "ГОСТ 123"), fragment(2, "Служебное наименование")]
    ledger = source_coverage_ledger(fragments, [])

    def result():
        req = TURequirement(id="req", clause_number="1", category=RequirementCategory.other, text="Параметр")
        return CheckRequirementsResponse(checked_requirements=[
            RequirementCheckItem(id="check", requirement=req, status=RequirementStatus.fulfilled,
                                 confidence_score=0.9),
        ], stats={})

    incomplete = result()
    apply_source_coverage_guard(incomplete, ledger, reviewed_fragment_ids={"f1"})
    assert incomplete.checked_requirements[0].status == RequirementStatus.needs_review
    reviewed = result()
    apply_source_coverage_guard(reviewed, ledger, reviewed_fragment_ids={"f1", "f2"})
    assert reviewed.checked_requirements[0].status == RequirementStatus.fulfilled
    assert reviewed.trace_info["source_coverage"]["complete"] is False
    assert reviewed.trace_info["source_coverage"]["verdict_policy"] == "local_evidence_only"
    ledger["document_completeness"] = "declared_incomplete"
    explicit = result()
    apply_source_coverage_guard(explicit, ledger, reviewed_fragment_ids={"f1", "f2"})
    assert explicit.checked_requirements[0].status == RequirementStatus.needs_review

    ocr = fragment(3, "Частота 50 + 0,2 Гц")
    ocr.extraction_method = "ocr"
    ledger = source_coverage_ledger([ocr], [])
    ocr_candidates = planned_candidates(source_candidates([ocr], ledger, side="znp"), 100)
    assert len(ocr_candidates) == 1
    assert "ocr_numeric_operator_unverified" in ocr_candidates[0].atom.warnings
    assert ocr_candidates[0].atom.sources[0].text == ocr.text
    unsafe = result()
    apply_source_coverage_guard(unsafe, ledger, reviewed_fragment_ids={"f3"})
    assert unsafe.checked_requirements[0].status == RequirementStatus.needs_review


def test_local_recovery_only_complete_prescription_without_paid_budget():
    from app.requirements.source_recovery import local_recovery_roles
    sources = [fragment(1, "Предусмотреть резервное питание насосов."),
               fragment(2, "При необходимости установить."),
               fragment(3, "630")]
    ledger = source_coverage_ledger(sources, [], side="tu")
    candidates = source_candidates(sources, ledger, side="tu")
    assert local_recovery_roles(candidates) == {"f1": "technical"}
    assert planned_candidates(candidates, 0) == []
    assert all(c.fragment_id != "f1" for c in planned_candidates(candidates, 100))
    assert candidates[0].atom.sources[0].text == sources[0].text
    assert "context_scope_requires_review" in candidates[0].atom.warnings
    assert local_recovery_roles(source_candidates(sources, ledger, side="tu",
                                                  layout_unverified=True)) == {}


def test_table_role_review_preserves_structure_warning_and_offsets():
    source = fragment(1, "КЛ-31 | 6 кВ | КЛ-32 | 10 кВ")
    source.container_id = "table_structure_unverified:1"
    ledger = source_coverage_ledger([source], [])
    candidate = source_candidates([source], ledger, side="tu")[0]
    assert candidate.payload is not None
    assert "table_structure_unverified" in candidate.atom.warnings
    span = candidate.atom.sources[0]
    assert source.text[span.start_offset:span.end_offset] == span.text
    assert candidate.local_role is None
