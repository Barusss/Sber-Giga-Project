"""Small synthetic controls for defects observed in the Test10 trace."""
from app.requirements.coverage import build_obligations, validate_coverage_response
from test_znp_first import requirement, atom


def evidence(tu, znp, link_id="link", **kwargs):
    return dict(link_id=link_id, tu_quote=tu, quote=znp, atom_text=znp,
                clause_number="1", warnings=[], relation="supports", **kwargs)


def positive(*ids):
    return dict(covered=True, object_consistent=True, reasoning="Совпадает", evidence_ids=list(ids))


def test_approval_party_is_not_interchangeable_with_assignment_party():
    tu = "Уставки РЗА согласовываются с Ростехнадзором. Задания выдаёт Ростехнадзор."
    req = requirement(tu)
    zn = "Уставки РЗА согласовываются с АО «СО ЕЭС». Задания выдаёт Ростехнадзор."
    o = build_obligations(req)[0]
    assert validate_coverage_response(req, o, [evidence(tu, zn)], positive("link"))["status"] == "needs_review"
    assert validate_coverage_response(req, o, [evidence(tu, tu)], positive("link"))["status"] == "fulfilled"


def test_targeted_catalog_has_exact_ranges_for_each_condition():
    from types import SimpleNamespace
    from app.requirements.znp_first import ZnPFirstAgent
    from test_evidence_ranges import comparison_fixture
    tu, zn, fragments = comparison_fixture()
    tu.text = "Предусмотреть:\n- Заземление;\n- Молниезащита."
    tu.sources[0].update(text=tu.text, end_offset=len(tu.text))
    fragments[tu.fragment_id].text = tu.text
    agent = ZnPFirstAgent(evidence_version=2)
    agent.bind_source_document("znp", fragments, tu_document_id="tu")
    obs = build_obligations(tu)
    payload = agent._targeted_payload(tu, [{"clause_id": zn.id, "obligation_ids": [o.id for o in obs]}], {zn.id: zn})
    for o, row in zip(obs, payload["obligations"]):
        assert row["range_ids"]
        for key in row["range_ids"]:
            sid, start, end = payload["evidence_ranges"][key]
            assert payload["range_sources"][sid][start:end] == o.source_quote
    assert not payload["tu_requirement"]["range_ids"]


def test_normative_retrieval_prioritizes_exact_document_identifier():
    from app.requirements.tools import tool_search_znp_clauses
    query = "ГОСТ Р 21.101-2020 Система проектной документации для строительства"
    wrong = atom(1, "ГОСТ Р 21.102-2020 Система проектной документации для строительства")
    right = atom(2, "Проектирование по ГОСТ Р 21.101-2020")
    result = tool_search_znp_clauses(query, [wrong, right], top_k=1)
    assert result[0]["clause_id"] == right.id


def test_coverage_excludes_foreign_condition_and_wrong_normative_document():
    from app.requirements.coverage import obligation_evidence
    req = requirement("Требования:\n- ГОСТ Р 21.101-2020;\n- ГОСТ Р 8.563-2009.")
    first, second = build_obligations(req)
    foreign = evidence(second.text, second.text, "foreign", obligation_id=second.id)
    wrong = evidence(req.text, "Водоподготовка по ГОСТ Р 8.563-2009", "wrong")
    correct = evidence(first.text, first.text, "correct")
    assert [r["link_id"] for r in obligation_evidence(first, [foreign, wrong, correct])] == ["correct"]
    assert validate_coverage_response(req, first, [foreign, wrong, correct], positive("foreign"))["status"] == "needs_review"


def test_invalid_targeted_quote_is_not_reported_as_judged():
    import json
    from app.ai.embeddings import EmbeddingService
    from app.requirements.znp_first import ZnPFirstAgent
    class Model:
        def complete_json(self, *, system_prompt, user_prompt):
            p = json.loads(user_prompt)
            if "znp_candidates" in p:
                return {"links": [{"atom_id": c["atom_id"], "obligation_id": oid,
                    "tu_quote": p["tu_requirement"]["text"], "znp_quote": c["text"],
                    "relation": "supports", "confidence": .95}
                    for c in p["znp_candidates"] for oid in c["obligation_ids"]]}
            return {"links": [], "search_more": False}
    req = requirement("Предусмотреть:\n- Заземление;\n- Молниезащита.")
    result = ZnPFirstAgent(ai_client=Model(), embedder=EmbeddingService(enabled=False),
                           batch_size=6).verify_all([req], [atom(1, "Заземление и молниезащита.")])
    pairs = result.checked_requirements[0].validation_details["targeted_diagnostics"]["pairs"]
    assert pairs and all(row["status"] == "invalid_response" for row in pairs)


def test_audit_distinguishes_explicit_unrelated_subject_from_uncertainty():
    from app.requirements.coverage import assess_conflicts
    req = requirement("Предусмотреть электромагнитную совместимость вторичного оборудования.")
    zn = atom(1, "Структура АСУ ТП: серверы и рабочие станции.")
    o = build_obligations(req)[0]
    row = dict(atom_id=zn.id, obligation_ids=[o.id], text=zn.text, clause_number="13.2",
               sources=[], fragment_id=zn.fragment_id, page=zn.page)
    class Model:
        def complete_json(self, **kwargs):
            return {"conflicts": [], "uncertain_ids": [], "decisions": [
                {"atom_id": zn.id, "obligation_id": o.id, "status": "not_applicable",
                 "reasoning": "Разные предметы", "tu_quote": req.text, "znp_quote": zn.text}]}
    confirmed, uncertain, _, errors = assess_conflicts(req, [row], Model())
    assert not confirmed and not uncertain and not errors
    assert row["audit_explicitly_cleared"]


def test_boiler_parameters_in_parentheses_remain_bound_to_boiler():
    from app.requirements.tools import tool_verify_engineering_params
    tu = "котёл-утилизатор (КУ) паропроизводительностью 280 т/ч (с параметрами пара 12,5\n МПа, 540 °С)"
    zn = "котёл-утилизатор (КУ) паропроизводительностью 280 т/ч (12,5 МПа, 540 °С)"
    assert tool_verify_engineering_params(tu, zn)["supports_safe"]
    assert not tool_verify_engineering_params(tu, zn.replace("540", "530"))["supports_safe"]
    assert not tool_verify_engineering_params(tu, zn.replace("котёл-утилизатор (КУ)", "газовая турбина"))["supports_safe"]


def test_wrapped_line_name_is_not_split_into_unmarked_list_item():
    req = requirement("Мероприятия:\n1. Реконструкция ВЛ «Уруссу — Азнакаево» и «Уруссу\n   — Бавлы» с заменой провода;\n2. Установка панелей РЗА.")
    obs = build_obligations(req)
    assert len(obs) == 2
    assert "Бавлы" in obs[0].text


def test_unrelated_native_table_rule_does_not_mark_prose():
    import fitz
    from app.documents.parser import extract_blocks
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((40, 50), "1.1. Install protective equipment.")
    page.insert_text((40, 400), "Device          Power")
    page.draw_line((40, 390), (260, 390))
    blocks = extract_blocks(pdf.tobytes(), ".pdf")
    assert next(b for b in blocks if "protective equipment" in b.text).container_id is None
