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
