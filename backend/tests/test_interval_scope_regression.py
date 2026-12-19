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
