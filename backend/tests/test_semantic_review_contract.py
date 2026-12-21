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


@pytest.mark.parametrize("stated_party,expected", [
    ("АО «СО ЕЭС»", "needs_review"),
    ("Ростехнадзором", "fulfilled"),
])
def test_detailed_review_cannot_waive_different_approval_party(stated_party, expected):
    """Reproduce the acceptance failure with actual, independently grounded quotes."""
    from types import SimpleNamespace
    from app.requirements.schemas import TURequirement, ZNPClause
    from app.requirements.tools import classify_requirement_category
    from app.requirements.znp_first import ZnPFirstAgent

    tu = "Уставки РЗА согласовываются с Ростехнадзором."
    zn = f"Уставки РЗА согласовываются с {stated_party}."

    def source(fid, text):
        return {"fragment_id": fid, "page": 1, "start_offset": 0,
                "end_offset": len(text), "text": text}

    req = TURequirement(id="t", clause_number="1", category=classify_requirement_category(tu),
                        text=tu, fragment_id="tf", fragment_text=tu, sources=[source("tf", tu)])
    atom = ZNPClause(id="z", clause_number="1", text=zn, fragment_id="zf",
                     fragment_text=zn, sources=[source("zf", zn)])
    fragments = {
        fid: SimpleNamespace(id=fid, document_id=doc, page=1, text=text, block_type="paragraph")
        for fid, doc, text in [("tf", "tu", tu), ("zf", "znp", zn)]
    }
    link = ZnPFirstAgent._validated_link(
        atom, req, {"relation": "supports", "confidence": .95, "tu_quote": tu, "znp_quote": zn},
        .9, fragments_by_id=fragments, znp_document_id="znp", distinct_evidence=True)
    assert link is not None
    obligation, = build_obligations(req)
    reply = {
        "covered": True, "object_consistent": True, "evidence_ids": [link["link_id"]],
        "parameters_verified": True, "all_required_parts_covered": True, "uncovered_parts": [],
        "checks": [{"tu_quote": tu, "evidence_ids": [link["link_id"]],
                    "znp_quote": zn, "reasoning": "Сопоставление цитат"}],
    }
    result = validate_coverage_response(req, obligation, [link], reply)
    assert result["status"] == expected
    assert ("approval_party_mismatch" in result["blocking_reasons"]) == (expected == "needs_review")
    assert result["model_covered"] is True
    assert result["evidence_ids"] == [link["link_id"]]
