"""Conservative structural coverage regressions (offline)."""
import pytest

from app.requirements.coverage import build_obligations
from test_znp_first import requirement


@pytest.mark.parametrize("text,expected", [
    ("2.1.4. Категория электроснабжения собственных нужд — I, по условиям бесперебойности питания. "
     "Резервирование — от пускорезервного трансформатора и автономных источников (ДЭС 2×630 кВт).",
     ["2.1.4. Категория электроснабжения собственных нужд — I, по условиям бесперебойности питания.",
      "Резервирование — от пускорезервного трансформатора и автономных источников (ДЭС 2×630 кВт)."]),
    ("Напряжение питания — 10 кВ. Степень защиты — IP54.",
     ["Напряжение питания — 10 кВ.", "Степень защиты — IP54."]),
    ("Предусмотреть насос Н-1. Давление на выходе — 0,5 МПа.",
     ["Предусмотреть насос Н-1.", "Давление на выходе — 0,5 МПа."]),
])
def test_explicit_independent_fields_keep_literal_spans_and_parent_context(text, expected):
    req = requirement(text)
    obligations = build_obligations(req)
    assert [o.text for o in obligations] == expected
    assert all(o.source_quote == o.text and o.source_quote in text for o in obligations)
    assert all(o.context == text for o in obligations)
    assert len({o.id for o in obligations}) == len(expected)
    assert build_obligations(req) == obligations


@pytest.mark.parametrize("text", [
    "Напряжение питания — 10 кВ. Резервирование — от сети или ДЭС.",
    "Напряжение питания — 10 кВ. Резервирование — от сети при условии согласования.",
    "Напряжение питания — 10 кВ. При этом требуется согласование.",
    "Напряжение питания — 10 кВ. Это относится только к режиму пуска.",
    "Напряжение питания — от 6 до 10 кВ.",
])
def test_interdependent_fields_are_not_split(text):
    obligation, = build_obligations(requirement(text))
    assert obligation.text == text


def _link_for(req, quote, i, tu_quote=None):
    from app.requirements.znp_first import ZnPFirstAgent
    from test_znp_first import atom
    return ZnPFirstAgent._validated_link(
        atom(i, quote), req,
        {"relation": "supports", "confidence": .95,
         "tu_quote": tu_quote or req.text, "znp_quote": quote}, 1.0,
    )


def _positive(*links):
    return {"covered": True, "object_consistent": True,
            "evidence_ids": [link["link_id"] for link in links],
            "reasoning": "optimistic offline model stub"}


def test_category_and_reserve_sources_require_distinct_proof():
    from app.requirements.coverage import validate_coverage_response, all_obligations_covered
    req = requirement("Категория электроснабжения собственных нужд — I. "
                      "Резервирование — от пускорезервного трансформатора и автономных источников (ДЭС 2×500 кВт).")
    category, reserve = build_obligations(req)
    diesel = _link_for(req, "два ДЭС 500 кВт", 1)
    assert diesel["relation"] == "partial"
    assert diesel["missing_quote_facets"] == ["starting_reserve_transformer"]
    for obligation in (category, reserve):
        row = validate_coverage_response(req, obligation, [diesel], _positive(diesel))
        assert row["status"] == "needs_review"
        assert not all_obligations_covered([row])
    # A narrow, actually proved quote may still be a positive local link.
    narrow = _link_for(req, "два ДЭС 500 кВт", 2, "ДЭС 2×500 кВт")
    assert narrow["relation"] == "supports"
    assert "missing_required_facet:starting_reserve_transformer" in validate_coverage_response(
        req, reserve, [narrow], _positive(narrow))["blocking_reasons"]
    transformer = _link_for(req, "один ПРТ 110/16 кВ мощностью 16 МВА (пусковое/резервное питание)", 3,
                            "пускорезервного трансформатора")
    category_link = _link_for(req, "Категория электроснабжения собственных нужд — I.", 4, category.text)
    checks = [
        validate_coverage_response(req, category, [category_link, narrow, transformer], _positive(category_link)),
        validate_coverage_response(req, reserve, [category_link, narrow, transformer], _positive(narrow, transformer)),
    ]
    assert [row["status"] for row in checks] == ["fulfilled", "fulfilled"]
    assert all_obligations_covered(checks)


def test_balance_ownership_does_not_prove_operational_responsibility():
    from app.requirements.coverage import validate_coverage_response
    req = requirement("Граница балансовой принадлежности и эксплуатационной ответственности "
                      "устанавливается на вводах распределительного устройства.")
    balance = _link_for(req, "Граница балансовой принадлежности устанавливается на вводах распределительного устройства.", 1)
    responsibility = _link_for(req, "Граница ответственности за эксплуатацию устанавливается на вводах распределительного устройства.", 2)
    assert balance["relation"] == "partial"
    obligation, = build_obligations(req)
    assert validate_coverage_response(req, obligation, [balance], _positive(balance))["status"] == "needs_review"
    assert validate_coverage_response(req, obligation, [balance, responsibility],
                                      _positive(balance, responsibility))["status"] == "fulfilled"


def test_compound_facet_gate_does_not_require_both_branches_of_alternative():
    from app.requirements.coverage import missing_conjunctive_facets
    assert not missing_conjunctive_facets("Питание от ПРТ или ДЭС.", "Питание от ДЭС.")
    assert not missing_conjunctive_facets("Питание от ПРТ и ДЭС либо от сети.", "Питание от сети.")
    assert not missing_conjunctive_facets("Питание от ПРТ и ДЭС.", "Пускорезервный трансформатор и дизель-генератор.")


@pytest.mark.parametrize("stated,safe", [
    ("I категория надежности.", True),
    ("Категория питания: 1.", True),
    ("Категория электроснабжения II.", False),
    ("Два дизель-генератора.", False),
])
def test_reliability_category_field_notation(stated, safe):
    from app.requirements.tools import tool_verify_engineering_params
    observed = tool_verify_engineering_params("Категория электроснабжения собственных нужд — I.", stated)
    assert observed["extracted"]["tu"]["category"] == ["I"]
    assert observed["supports_safe"] is safe


def test_replay_snapshots_without_extraction_metadata_keep_source_warnings():
    from app.documents.parser import TABLE_REVIEW
    text = "Напряжение питания — 10 кВ. Степень защиты — IP54."
    req = requirement(text)
    req.sources = [{"fragment_id": "f", "page": 1, "start_offset": 0,
                    "end_offset": len(text), "text": text}]
    fragments = {"f": {"id": "f", "page": 1, "text": text, "block_type": "paragraph"}}
    assert len(build_obligations(req, fragments=fragments)) == 2
    req.warnings = [TABLE_REVIEW]
    assert all(o.uncertain_scope for o in build_obligations(req, fragments=fragments))
