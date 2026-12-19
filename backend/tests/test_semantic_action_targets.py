from app.requirements.coverage import protective_target_mismatch, build_obligations, validate_coverage_response
from app.requirements.schemas import TURequirement


def requirement(text):
    return TURequirement(id="req", clause_number="1", category="other", text=text)


def test_different_protection_target_does_not_confirm_obligation():
    required = "Предусмотреть защиту от падения деревьев."
    stated = "Предусмотреть защиту от перенапряжений."
    assert protective_target_mismatch(required, stated)
    assert not protective_target_mismatch(required, "Обеспечить защиту от падения деревьев.")
    req = requirement(required)
    obligation, = build_obligations(req)
    link = {"link_id": "e", "relation": "supports", "atom_text": stated,
            "quote": stated, "scope_consistent": True, "coverage_scope_consistent": True,
            "warnings": [], "confidence": .99}
    result = validate_coverage_response(req, obligation, [link],
        {"covered": True, "object_consistent": True, "evidence_ids": ["e"]})
    assert result["status"] == "needs_review"
    assert "technical_action_target_mismatch" in result["blocking_reasons"]


def test_numbered_independent_measures_keep_literal_text_and_alternatives():
    req = requirement("1. Установить насос. Разработать схему.")
    assert len(build_obligations(req)) == 2
    alternative = requirement("1. Установить насос или разработать схему.")
    assert len(build_obligations(alternative)) == 1
