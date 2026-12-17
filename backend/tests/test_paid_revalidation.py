"""Regression coverage for local gates discovered in the real DOCX run."""
import json
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from app.core.models import Fragment
from app.requirements.atomization import (
    DocumentAtom, atomize_fragments, is_identity_preamble,
)
from app.requirements.checkpoints import request_fingerprint
from app.requirements.coverage import (
    COVERAGE_PROMPT, build_obligations, coverage_payload, validate_coverage_response,
)
from app.requirements.schemas import AtomSource, RequirementCategory, TURequirement
from app.requirements.tools import tool_verify_engineering_params
from tools.revalidate_paid import (
    exact_coverage_reply, literal_source, ordered_sources, original_obligation,
    refresh_warnings,
)


@pytest.mark.parametrize("required,stated", [
    ("Номинальный ток отключения выключателей распределительного устройства 110 кВ должен быть не менее 31,5 кА.",
     "В распределительном устройстве 110 кВ установить выключатели с номинальным током отключения 31,5 кА."),
    ("Время переключения на резерв не более 0,5 с",
     "Время перехода на резервный источник питания собственных нужд составляет 0,5 с."),
    ("Номинальный ток отключения выключателя не менее 31,5 кА.",
     "Номинальный ток отключения выключателя составляет 40 кА."),
])
def test_explicit_value_satisfies_inclusive_limit(required, stated):
    result = tool_verify_engineering_params(required, stated)
    assert result["supports_safe"], result


@pytest.mark.parametrize("required,stated", [
    ("Время переключения на резерв не более 0,5 с.",
     "Время переключения на резерв составляет 0,7 с."),
    ("Время переключения должно быть менее 0,5 с.",
     "Время переключения составляет 0,5 с."),
    ("Ток отключения выключателя КЛ-1 не менее 31,5 кА.",
     "Ток отключения выключателя КЛ-2 составляет 31,5 кА."),
    ("Время переключения на резерв не более 0,5 с.",
     "Время переключения на резерв составляет примерно 0,5 с."),
    ("Время переключения на резерв не более 0,5 с.",
     "Время переключения на резерв не менее 0,5 с."),
    ("Время переключения на резерв не более 0,5 с.",
     "Время переключения на резерв составляет от 0,3 до 0,8 с."),
])
def test_limit_does_not_certify_violating_unrelated_or_uncertain_value(required, stated):
    assert not tool_verify_engineering_params(required, stated)["supports_safe"]


def test_reactive_power_unit_sign_and_ip_designations_are_not_lost():
    left = "4 | Нижняя граница реактивной мощности | Мвар | −60"
    right = "4 | Реактивная мощность (потребление) | Мвар | −60"
    result = tool_verify_engineering_params(left, right)
    assert result["supports_safe"], result
    assert any(q["unit"] == "мвар" and q["value"] == "-60"
               for q in result["extracted"]["tu"]["quantities"])
    assert not tool_verify_engineering_params(left, right.replace("−60", "+60"))["supports_safe"]
    assert tool_verify_engineering_params("Шкаф наружной установки IP54.",
                                          "Наружный шкаф IP54.")["supports_safe"]
    assert not tool_verify_engineering_params("Шкаф наружной установки IP54.",
                                              "Наружный шкаф IP31.")["supports_safe"]


def test_voltage_in_label_cannot_certify_unbound_table_columns():
    left = "Шины 110 кВ, нормальный режим | 18,5 | 21,0"
    for right in (left, "Шины 110 кВ, нормальный режим | 22,8 | 26,3"):
        result = tool_verify_engineering_params(left, right)
        assert not result["supports_safe"]
        assert "table_column_scope_unknown" in result["mismatch_types"]


def frag(fid, pos, text, block="paragraph", section="1. Оборудование", container=None):
    return Fragment(id=fid, document_id="doc", page=1, position=pos,
                    text=text, block_type=block, section_path=section,
                    container_id=container)


def test_branch_identity_preserves_literal_context_without_scope_poisoning():
    identity = SimpleNamespace(text="АО «Учебные сети»\nФилиал — Северный Завод")
    assert is_identity_preamble([identity])
    assert not is_identity_preamble([identity, SimpleNamespace(text="Только при наличии защиты:")])
    f = [frag("title", 0, "АО «Учебные сети»", section=None),
         frag("branch", 1, "Филиал — Северный Завод", section=None),
         frag("h", 2, "1. Оборудование", "heading"),
         frag("body", 3, "1.1. Предусмотреть защиту линии.")]
    child = next(a for a in atomize_fragments("doc", f) if "body" in {s.fragment_id for s in a.sources})
    assert "context_scope_requires_review" not in child.warnings
    assert {"title", "branch"}.issubset({s.fragment_id for s in child.context_sources})


def test_proven_ordinal_table_cell_is_not_a_prose_parent():
    f = [frag("h", 0, "1. Оборудование", "heading"),
         frag("header", 1, "№ | Параметр | Ед. изм. | Значение",
              "table_row", container="docx-table-1"),
         frag("row", 2, "1 | Номинальная мощность | МВт | 40",
              "table_row", container="docx-table-1"),
         frag("h2", 3, "2. Защита", "heading", section="2. Защита"),
         frag("body", 4, "1.1. Предусмотреть защиту линии.", section="2. Защита")]
    atoms = atomize_fragments("doc", f)
    child = next(a for a in atoms if "body" in {s.fragment_id for s in a.sources})
    assert "parent_scope_unresolved" not in child.warnings
    assert "row" not in {s.fragment_id for s in child.context_sources}
    # Without a verified ordinal header, keep the old conservative behavior.
    f[1].text = "Группа | Обязательство | Условие | Значение"
    child = next(a for a in atomize_fragments("doc", f) if "body" in {s.fragment_id for s in a.sources})
    assert "parent_scope_unresolved" in child.warnings


def test_explicit_unit_headers_only_attach_to_their_table():
    f = [frag("h", 0, "1. Оборудование", "heading"),
         frag("header", 1, "Режим | Ток КЗ, кА | Термический показатель, кА·√с",
              "table_row", container="docx-table-1"),
         frag("data", 2, "Шины 110 кВ | 18,5 | 21,0",
              "table_row", container="docx-table-1"),
         frag("other", 3, "Шины 220 кВ | 18,5 | 21,0",
              "table_row", container="docx-table-2")]
    atoms = atomize_fragments("doc", f)
    data = next(a for a in atoms if "data" in {s.fragment_id for s in a.sources})
    other = next(a for a in atoms if "other" in {s.fragment_id for s in a.sources})
    assert "header" in {s.fragment_id for s in data.context_sources}
    assert "header" not in {s.fragment_id for s in other.context_sources}
    assert not any({s.fragment_id for s in a.sources} & {s.fragment_id for s in a.context_sources}
                   for a in atoms)


def requirement(text_value, **kwargs):
    return TURequirement(id="req", clause_number="1.1", category=RequirementCategory.power,
                         text=text_value, **kwargs)


def test_whole_clause_numeric_warning_is_rechecked_for_individual_obligation():
    req = requirement("1.1. Предусмотреть:\n– автоматическое включение резерва;\n"
                      "– время переключения на резерв не более 0,5 с.")
    obligations = build_obligations(req)
    assert len(obligations) == 2
    answer = {"covered": True, "object_consistent": True, "evidence_ids": ["one"]}
    evidence = {"link_id": "one", "scope_consistent": True,
                "warnings": ["engineering_params_unknown"],
                "atom_text": "Предусмотрено автоматическое включение резерва."}
    assert validate_coverage_response(req, obligations[0], [evidence], answer)["status"] == "fulfilled"
    assert validate_coverage_response(req, obligations[1], [evidence], answer)["status"] == "needs_review"
    for warning in ("context_scope_requires_review", "parent_scope_unresolved", "unknown_warning"):
        suspect = {**evidence, "warnings": [warning]}
        assert validate_coverage_response(req, obligations[0], [suspect], answer)["status"] == "needs_review"
    denied = {**answer, "covered": False}
    assert validate_coverage_response(req, obligations[0], [evidence], denied)["status"] == "needs_review"


def test_exact_old_coverage_checkpoint_reconstructed_after_jsonb_key_sorting():
    source = {"fragment_id": "f", "page": 1, "start_offset": 0, "end_offset": 3, "text": "abc"}
    req = requirement("Время переключения на резерв не более 0,5 с.", context_sources=[source])
    obligation = build_obligations(req)[0]
    evidence = [{"link_id": "one", "clause_number": "1.1", "tu_quote": req.text,
                 "quote": "Время переключения на резерв 0,5 с.", "atom_text": "Время переключения на резерв 0,5 с.",
                 "context_sources": [source], "warnings": ["context_scope_requires_review"]}]
    fingerprint = request_fingerprint(COVERAGE_PROMPT,
        json.dumps(coverage_payload(req, obligation, evidence), ensure_ascii=False))
    saved = {"covered": True, "object_consistent": True, "evidence_ids": ["one"]}
    reordered = json.loads(json.dumps(asdict(obligation), sort_keys=True))
    reconstructed = original_obligation(reordered)
    req.context_sources = ordered_sources([dict(sorted(source.items()))])
    evidence[0]["context_sources"] = ordered_sources([dict(sorted(source.items()))])
    assert exact_coverage_reply(req, reconstructed, evidence, {fingerprint: saved}) == saved
    assert exact_coverage_reply(req, reconstructed, evidence, {}) is None
    # Provenance warnings are no longer sent to the model, so changing
    # them does not change the semantic request. The current local gate
    # still independently blocks a structurally unverified source.
    evidence[0]["warnings"] = ["table_structure_unverified"]
    assert exact_coverage_reply(req, reconstructed, evidence, {fingerprint: saved}) == saved
    assert validate_coverage_response(req, reconstructed, evidence, saved)["status"] == "needs_review"
    evidence[0]["warnings"] = []
    assert exact_coverage_reply(req, reconstructed, evidence, {fingerprint: saved}) == saved
    evidence[0]["context_sources"] = [{**source, "text": "def"}]
    assert exact_coverage_reply(req, reconstructed, evidence, {fingerprint: saved}) is None


def test_revalidation_cannot_clear_warnings_for_changed_source_or_context():
    span = AtomSource("f", 1, 0, 3, "abc")
    req = requirement("abc", sources=[asdict(span)], warnings=["context_scope_requires_review"])
    atom = DocumentAtom("a", "doc", "1.1", "abc", None, (span,), (), ())
    current, state = refresh_warnings(req, atom)
    assert state == "same_context" and current.warnings == []
    changed, state = refresh_warnings(req, replace(atom, context_sources=(span,)))
    assert state == "context_changed" and changed.warnings == req.warnings
    assert literal_source(asdict(span), {"f": SimpleNamespace(document_id="doc", text="abc")}, "doc")
    assert not literal_source(asdict(span), {"f": SimpleNamespace(document_id="other", text="abc")}, "doc")
