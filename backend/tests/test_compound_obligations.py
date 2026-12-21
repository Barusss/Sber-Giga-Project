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
