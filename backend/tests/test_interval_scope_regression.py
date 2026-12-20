import pytest
from app.requirements.tools import tool_verify_engineering_params, scoped_scalar_parameters


@pytest.mark.parametrize("required,stated", [
    ("от 30 до 100 МВт", "30–100 МВт"),
    ("Мощность от 30 до 100 МВт", "Мощность 30–100 МВт"),
])
def test_equivalent_interval_not_flagged(required, stated):
    result = tool_verify_engineering_params(required, stated)
    assert "range_scope_unknown" not in result["mismatch_types"]


def test_different_interval_remains_unresolved():
    result = tool_verify_engineering_params("Мощность от 30 до 100 МВт", "Мощность 30–90 МВт")
    assert "range_scope_unknown" in result["mismatch_types"]


def test_interval_endpoint_is_not_a_scalar_rating():
    assert not scoped_scalar_parameters("Мощность генератора 30–100 МВт")


def test_different_objects_do_not_gain_numeric_confirmation():
    result = tool_verify_engineering_params("Мощность генератора от 30 до 100 МВт",
                                           "Мощность трансформатора 30–100 МВт")
    assert not result["supports_safe"]


@pytest.mark.parametrize("required,stated", [
    ("1.1. Рабочий диапазон мощности установки М-1: от 30 до 100 МВт.",
     "2.1. Диапазон мощности установки М-1: 30–100 МВт."),
    ("Диапазон мощности установки М-1: 30–100 МВт.",
     "Диапазон мощности установки М-1: 30000–100000 кВт."),
    ("Диапазон 10–20 кВ.", "Диапазон 10000–20000 В."),
])
def test_exact_scoped_interval_with_punctuation_and_units(required, stated):
    result = tool_verify_engineering_params(required, stated)
    assert result["comparison_status"] == "match", result
    assert result["supports_safe"]
    assert result["extracted"]["tu"]["ranges"][0]["unit"] != "1"


@pytest.mark.parametrize("required,stated", [
    ("Диапазон мощности установки М-1: 30–100 МВт.",
     "Диапазон мощности установки М-2: 30–100 МВт."),
    ("Диапазон мощности 30–100 МВт в нормальном режиме.",
     "Диапазон мощности 30–100 МВт в аварийном режиме."),
    ("Допустимый диапазон мощности 30–100 МВт.",
     "Фактический диапазон мощности 30–100 МВт."),
    ("Диапазон мощности 30–100 МВт.", "Мощность 70 МВт."),
    ("Диапазон мощности 30–100 МВт.", "Диапазон мощности 100–30 МВт."),
    ("Для питания шкафа Ш-1 допускается линия КЛ-1 либо линия КЛ-2.",
     "Для питания шкафа Ш-1 используется линия КЛ-2."),
])
def test_different_scope_bounds_and_alternatives_stay_unresolved(required, stated):
    assert not tool_verify_engineering_params(required, stated)["supports_safe"]


@pytest.mark.parametrize("required,stated", [
    ("Г-5: частота от 50 Гц до 50 Гц.", "Г-5: частота 50 Гц."),
    ("Частота от 40 Гц до 60 Гц.", "Частота 40–60 Гц."),
    ("Мощность от 20 МВт до 30 МВт.", "Мощность 20–30 МВт."),
    ("Т-4: мощность 100 МВА.", "Т-4: мощность 100 МВА."),
])
def test_explicit_repeated_units_and_same_tag(required, stated):
    assert tool_verify_engineering_params(required, stated)["comparison_status"] == "match"


@pytest.mark.parametrize("required,stated", [
    ("Г-5: частота от 50 Гц до 50 Гц.", "Г-6: частота 50 Гц."),
    ("Г-5: частота от 50 Гц до 50 Гц.", "Г-5: частота 50 Гц в аварийном режиме."),
    ("Г-5: частота от 50 Гц до 50 Гц.", "Г-5: частота около 50 Гц."),
    ("Г-5: частота от 50 Гц до 50 Гц.", "Г-5: частота 50–60 Гц."),
    ("Г-5: частота от 40 Гц до 60 Гц.", "Г-5: частота 50 Гц."),
    ("Г-5: допустимый диапазон частоты от 50 Гц до 50 Гц.", "Г-5: частота 50 Гц."),
    ("Частота от 40 Гц до 60 кГц.", "Частота 40 Гц."),
    ("Т-4: мощность 100 МВА.", "Другой объект X-3: мощность 100 МВА."),
])
def test_repeated_units_or_object_scope_do_not_create_false_match(required, stated):
    result = tool_verify_engineering_params(required, stated)
    assert not result["supports_safe"], result
    assert result["comparison_status"] == "unknown"
