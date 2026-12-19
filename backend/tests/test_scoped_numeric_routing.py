import pytest
from app.requirements.coverage import scoped_numeric_signal


@pytest.mark.parametrize("required,stated,expected", [
    ("Мощность генератора 110 МВт.", "Мощность генератора 111 МВт.", True),
    ("Мощность генератора 110 МВт.", "Мощность генератора 110 МВт.", False),
    ("Мощность генератора 110 МВт.", "Мощность трансформатора 111 МВт.", False),
    ("Мощность генератора 110 МВт в нормальном режиме.",
     "Мощность генератора 111 МВт в аварийном режиме.", False),
    ("Мощность генератора 110 МВт.", "Мощность генератора 111.", False),
    ("Мощность генератора 110 МВт.", "Мощность генератора 110000 кВт.", False),
])
def test_scoped_numeric_signal(required, stated, expected):
    assert scoped_numeric_signal(required, stated) is expected


@pytest.mark.parametrize("required,stated,expected", [
    ("31.1. Для линии КЛ-91 предусмотреть номинальное напряжение 110 кВ.",
     "31.1. Линия КЛ-91: номинальное напряжение 111 кВ.", True),
    ("Линия КЛ-91: номинальное напряжение 110 кВ.",
     "Линия КЛ-92: номинальное напряжение 111 кВ.", False),
    ("Линия КЛ-91: напряжение 110 кВ.",
     "Линия КЛ-91 или КЛ-92: напряжение 111 кВ.", False),
    ("Линия КЛ-91: напряжение не менее 110 кВ.",
     "Линия КЛ-91: напряжение 111 кВ.", False),
    ("Линия КЛ-91: напряжение 110 кВ.",
     "Линия КЛ-91: напряжение 110000 В.", False),
])
def test_explicit_object_numeric_signal(required, stated, expected):
    assert scoped_numeric_signal(required, stated) is expected


def test_uncovered_numbered_line_reaches_independent_audit():
    import json
    from test_znp_p0 import agent, req, znp

    class NoMatchingAI:
        def complete_json(self, *, system_prompt, user_prompt):
            payload = json.loads(user_prompt)
            if "candidates" in payload and "tu_candidates" not in payload:
                return {"conflicts": [{
                    "atom_id": payload["candidates"][0]["atom_id"],
                    "tu_quote": "110 кВ", "znp_quote": "111 кВ",
                    "reasoning": "Разное напряжение одной линии",
                }], "uncertain_ids": []}
            return {"links": [], "search_more": False, "covered": False,
                    "evidence_ids": [], "object_consistent": False}

    result = agent(NoMatchingAI()).verify_all(
        [req("31.1. Для линии КЛ-91 предусмотреть номинальное напряжение 110 кВ.")],
        [znp(1, "31.1. Линия КЛ-91: номинальное напряжение 111 кВ.")])
    item = result.checked_requirements[0]
    audit = item.validation_details["contradiction_audit"]
    assert audit["candidate_count"] == 1
    assert audit["candidates_checked"] == 1
    assert not audit["skipped_uncovered"]
    assert audit["confirmed"][0]["atom_id"] == "z-1"
    assert item.status.value == "needs_review"
