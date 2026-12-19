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
