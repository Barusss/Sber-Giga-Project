"""Synthetic regressions for PGU-236 evidence validation."""
import pytest

from app.requirements.tools import tool_verify_engineering_params as check
from app.requirements.coverage import parameter_scope_disjoint


@pytest.mark.parametrize("required,stated,safe", [
    ("ГТ 174,4 МВт", "ГТ 174,4 МВт; ПТ 65 МВт", True),
    ("ГТ 174,4 МВт", "ГТ 65 МВт; ПТ 174,4 МВт", False),
    ("ГТ-1 174,4 МВт", "ГТ-2 174,4 МВт", False),
    ("СОПТ 220 В", "СОПТ 110 В", False),
    ("СОПТ 220 В", "СОПТ 0,22 кВ", True),
    ("ДЭС 2×630 кВт", "ДЭС 630 кВт", False),
    ("ГТ 174,4 МВт", "ГТ 174,4 МВт\nГТ | 150 МВт", False),
])
def test_scoped_engineering_evidence(required, stated, safe):
    assert check(required, stated)["supports_safe"] is safe


def test_delivery_and_dc_supply_are_disjoint():
    assert parameter_scope_disjoint("Выдача мощности 110 кВ", "СОПТ 110 В")
    assert not parameter_scope_disjoint("СОПТ 220 В", "СОПТ 110 В")
