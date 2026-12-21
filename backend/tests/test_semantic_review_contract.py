"""Offline regression tests for the division between code and semantic review."""
import pytest

from app.requirements.coverage import build_obligations, validate_coverage_response
from app.requirements.tools import tool_verify_engineering_params
from test_znp_first import requirement


@pytest.mark.parametrize("stated,safe", [
    ("Генератор Г-1: номинальная мощность 2000 кВт", True),
    ("Генератор Г-2: номинальная мощность 2000 кВт", False),
    ("Генератор Г-1: номинальная мощность 3000 кВт", False),
])
def test_conversion_requires_same_identified_rating(stated, safe):
    result = tool_verify_engineering_params(
        "Номинальная мощность генератора Г-1 должна составлять 2 МВт.", stated)
    assert result["supports_safe"] is safe


def test_equipment_alternative_is_not_unparsed_number():
    result = tool_verify_engineering_params(
        "Для питания шкафа Ш-1 допускается линия КЛ-1 либо линия КЛ-2.",
        "Для питания шкафа Ш-1 используется линия КЛ-2.")
    assert result["verification_status"] == "not_applicable"
    assert result["supports_safe"]


def check(req_text, zn, *, detailed=True, wrong_anchor=False, covered=True, warnings=()):
    req = requirement(req_text)
    obligation, = build_obligations(req)
    link = {"link_id": "e", "quote": zn, "atom_text": zn, "tu_quote": req.text,
            "warnings": list(warnings), "scope_consistent": True, "coverage_scope_consistent": True}
    reply = {"covered": covered, "object_consistent": True, "evidence_ids": ["e"]}
    if detailed:
        reply.update(parameters_verified=True, all_required_parts_covered=True, uncovered_parts=[],
                     checks=[{"tu_quote": req_text, "evidence_ids": ["e"],
                              "znp_quote": "несуществующая цитата" if wrong_anchor else zn,
                              "reasoning": "Проверено смысловое соответствие выбранной цитаты"}])
    return validate_coverage_response(req, obligation, [link], reply)


def test_detailed_review_can_resolve_lexical_uncertainty():
    tu = "Обеспечить защиту от падения деревьев."
    zn = "Обеспечить защиту от обрушения древесных насаждений."
    assert check(tu, zn, detailed=False)["status"] == "needs_review"
    assert check(tu, zn, wrong_anchor=True)["status"] == "needs_review"
    assert check(tu, zn)["status"] == "fulfilled"
    assert check(tu, zn, covered=False)["status"] == "needs_review"
    assert check(tu, zn, warnings=["table_structure_unverified"])["status"] == "needs_review"


def test_detailed_review_cannot_override_proven_mismatch():
    assert check("Мощность генератора Г-1 — 2 МВт.",
                 "Мощность генератора Г-1 — 3 МВт.")["status"] == "needs_review"
    assert check("Категория электроснабжения — I.",
                 "Установлены две ДЭС.")["status"] == "needs_review"
    assert check("Мощность генератора Г-1 — 2 МВт.",
                 "Мощность генератора Г-2 — 2 МВт.")["status"] == "needs_review"
