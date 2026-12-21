"""Checked equality, contradiction and insufficient numerical evidence differ."""
import pytest

from app.requirements.tools import tool_verify_engineering_params
from app.requirements.schemas import TURequirement, ZNPClause, RequirementCategory
from app.requirements.znp_first import ZnPFirstAgent


@pytest.mark.parametrize("left,right", [
    ("Мощность станции 236 МВт.", "Мощность станции 236,0 МВт."),
    ("2 | Номинальная активная мощность | МВт | 236,0",
     "2 | Номинальная активная электрическая мощность | МВт | 236,0"),
    ("Мощность — 236 — МВт", "Мощность 236 МВт"),
    ("Диапазон коэффициента от -0,30 до +0,40 о.е.",
     "Диапазон коэффициента −0.30…+0.40 о.е."),
    ("Напряжение 110 кВ", "Напряжение 110 кВ"),
    ("Transformer power 10 MVA", "Transformer power 10 МВА"),
    ("Адрес: ул. Мира, д. 1.", "Адрес: ул. Мира, д. 1."),
])
def test_verified_match(left, right):
    result = tool_verify_engineering_params(left, right)
    assert result["comparison_status"] == "match"
    assert result["params_match"] is True


@pytest.mark.parametrize("left,right", [
    ("Расход топлива не более 240 г у.т./(кВт·ч)", "Расход топлива не более 260 г у.т./(кВт·ч)"),
    ("Время ≤ 240 с", "Время ≤ 260 с"),
    ("Время не менее 10 с", "Время не менее 5 с"),
    ("Время менее 10 с", "Время более 10 с"),
    ("Напряжение 110 кВ", "Напряжение 220 кВ"),
    ("Адрес: ул. Мира, д. 1.", "Адрес: ул. Мира, д. 2."),
])
def test_verified_mismatch(left, right):
    result = tool_verify_engineering_params(left, right)
    assert result["comparison_status"] == "mismatch"
    assert result["params_match"] is False


@pytest.mark.parametrize("left,right", [
    ("Предусмотреть защиту трансформатора", "Предусмотреть защиту трансформатора"),
    ("Мощность станции 8,6 МВт", "Мощность трансформатора 10 МВА"),
    ("Мощность станции 10 МВт", "Мощность трансформатора 10 МВт"),
    ("Длина 10 мм", "Длина 10 с"),
    ("Диапазон регулирования реактивной мощности | о.е. | −0,30…+0,40",
     "Диапазон регулирования реактивной мощности | о.е. | −0,30…+0,60"),
    ("Мощность станции от 5 до 10 МВт", "Мощность станции от 5 до 15 МВт"),
])
def test_insufficient_or_incomparable_parameters_are_unknown(left, right):
    result = tool_verify_engineering_params(left, right)
    assert result["comparison_status"] == "unknown"
    assert result["params_match"] is False


def test_missing_table_power_is_not_assumed_checked():
    result = tool_verify_engineering_params("Мощность станции | МВт | 236", "Предусмотреть станцию.")
    assert result["params_match"] is False
    assert result["comparison_status"] == "unknown"
    assert ["236", "мвт"] in [list(x) for x in result["extracted"]["tu"]["power"]]


def test_unknown_material_range_preserves_model_conflict_for_review():
    left = "Диапазон регулирования реактивной мощности | о.е. | −0,30…+0,40"
    right = "Диапазон регулирования реактивной мощности | о.е. | −0,30…+0,60"
    tu = TURequirement(id="t", clause_number="5", category=RequirementCategory.power, text=left)
    atom = ZNPClause(id="z", clause_number="5", text=right)
    link = ZnPFirstAgent._validated_link(atom, tu, dict(
        relation="conflicts", confidence=.95, tu_quote=left, znp_quote=right), .9)
    assert link["relation"] == "partial"
    assert link["proposed_relation"] == "conflicts"
    assert "engineering_params_unknown" in link["warnings"]


def test_unknown_material_range_cannot_automatically_support():
    left = "Диапазон регулирования мощности | о.е. | −0,30…+0,40"
    right = "Диапазон регулирования мощности | о.е. | −0,30…+0,60"
    tu = TURequirement(id="t", clause_number="5", category=RequirementCategory.power, text=left)
    atom = ZNPClause(id="z", clause_number="5", text=right)
    link = ZnPFirstAgent._validated_link(atom, tu, dict(
        relation="supports", confidence=.95, tu_quote=left, znp_quote=right), .9)
    assert link["relation"] == "partial"
    assert "engineering_params_unknown" in link["warnings"]


def test_object_values_cannot_be_swapped_inside_same_pair():
    result = tool_verify_engineering_params(
        "Мощность станции 10 МВт. Мощность трансформатора 20 МВт.",
        "Мощность станции 20 МВт. Мощность трансформатора 10 МВт.")
    assert result["comparison_status"] == "mismatch"
    assert result["params_match"] is False


def test_uncertain_range_does_not_erase_independent_verified_conflict():
    result = tool_verify_engineering_params(
        "Время не более 240 с. Диапазон коэффициента -0,30…+0,40 о.е.",
        "Время не более 260 с. Диапазон коэффициента -0,30…+0,60 о.е.")
    assert result["comparison_status"] == "mismatch"


def test_unparsed_material_number_cannot_be_certified_by_empty_extractor():
    result = tool_verify_engineering_params("Количество модулей 36 единиц.", "Предусмотреть модули.")
    assert result["comparison_status"] == "unknown"
    assert result["numeric_required"] is True
    assert result["supports_safe"] is False


def test_normative_code_is_not_a_range_even_with_range_in_description():
    result = tool_verify_engineering_params(
        "Диапазон регулирования по ГОСТ Р 12345-2020 для оборудования.",
        "Регулирование по ГОСТ Р 12345-2020.")
    assert result["extracted"]["tu"]["ranges"] == []
    assert result["params_match"] is True


def test_explicit_equipment_rows_do_not_mix_ratings():
    from app.requirements.tools import tool_verify_engineering_params as check
    assert check("газовая турбина 174,4 МВт",
                 "газовая турбина 174,4 МВт\nпаровая турбина 65 МВт")["supports_safe"]
    assert not check("газовая турбина 174,4 МВт",
                     "газовая турбина 170 МВт\nпаровая турбина 174,4 МВт")["supports_safe"]
    assert not check("ДЭС 2×630 кВт", "ДЭС 630 кВт")["supports_safe"]


def test_explicit_diesel_count_word_is_verified():
    from app.requirements.tools import tool_verify_engineering_params as check
    assert check("ДЭС 2×630 кВт", "два дизель-генератора 630 кВт")["supports_safe"]
    assert check("ДЭС 2×630 кВт", "два ДЭС 630 кВт")["supports_safe"]
    assert check("два ДЭС 630 кВт", "ДЭС 2×630 кВт")["supports_safe"]
    assert not check("два ДЭС 630 кВт", "ДЭС 630 кВт")["supports_safe"]
    assert not check("ДЭС 2×630 кВт", "три ДЭС 630 кВт")["supports_safe"]


def test_data_retention_years_are_not_unknown_lifetime():
    from app.requirements.tools import tool_verify_engineering_params as check
    assert check("хранение данных — не менее 3,5 лет",
                 "хранение данных — не менее 3,5 лет")["supports_safe"]
    assert not check("хранение данных — не менее 3,5 лет",
                     "срок службы — не менее 3,5 лет")["supports_safe"]


@pytest.mark.parametrize("stated,expected", [
    ("В состав блока входят ГТ 174,4 МВт, ПТ 65 МВт.", "match"),
    ("В состав блока входят ГТ 150 МВт, ПТ 174,4 МВт.", "mismatch"),
    ("Паровая турбина 174,4 МВт.", "unknown"),
    ("ГТ 174,4 МВт; ГТ 150 МВт.", "mismatch"),
])
def test_power_is_bound_to_turbine(stated, expected):
    result = tool_verify_engineering_params("Газовая турбина 174,4 МВт", stated)
    assert result["comparison_status"] == expected
    assert result["supports_safe"] is (expected == "match")


@pytest.mark.parametrize("stated,expected", [
    ("СОПТ 110 В.", "unknown"),
    ("Токопровод генератора 10,5 кВ.", "unknown"),
    ("Выдача мощности 110000 В.", "match"),
    ("Выдача мощности 220 кВ.", "mismatch"),
])
def test_voltage_axis_and_units(stated, expected):
    result = tool_verify_engineering_params("Выдача мощности 110 кВ", stated)
    assert result["comparison_status"] == expected


@pytest.mark.parametrize("stated,expected", [
    ("ГТ-2 174,4 МВт.", "unknown"),
    ("ГТ 174,4 МВт.", "unknown"),
    ("ГТ-1 174,4 МВт; ГТ-2 160 МВт.", "match"),
    ("ГТ-1 160 МВт; ГТ-2 174,4 МВт.", "mismatch"),
])
def test_scoped_scalar_keeps_turbine_identity(stated, expected):
    assert tool_verify_engineering_params("ГТ-1 174,4 МВт", stated)["comparison_status"] == expected


@pytest.mark.parametrize("required,stated", [
    ("ГТ 174,4 МВт", "ГТ 174,4 МВт\nГТ | 150 МВт"),
    ("СОПТ 220 В", "СОПТ 220 В\nСОПТ | 110 В"),
])
def test_scoped_scalar_does_not_ignore_unparsed_table_conflict(required, stated):
    assert not tool_verify_engineering_params(required, stated)["supports_safe"]


def test_scoped_power_with_unknown_second_object_does_not_fall_back_to_sets():
    from app.requirements.tools import tool_verify_engineering_params
    required = 'ГТ 174,4 МВт; агрегат 65 МВт'
    stated = 'ГТ 65 МВт; агрегат 174,4 МВт'
    assert not tool_verify_engineering_params(required, stated)['supports_safe']


def test_nominal_rating_is_not_maximum_rating():
    from app.requirements.tools import tool_verify_engineering_params
    assert not tool_verify_engineering_params("ГТ номинальная мощность 150 МВт",
                                              "ГТ максимальная мощность 150 МВт")["supports_safe"]
