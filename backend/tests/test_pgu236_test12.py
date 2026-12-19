"""Offline regressions for claim-scoped matching and targeted retrieval."""
from app.requirements.coverage import build_obligations
from test_znp_first import requirement


def test_independent_explicit_prescriptions_are_distinct_claims():
    req = requirement('Предусмотреть насос Н-1. Предусмотреть датчик Д-1.')
    claims = build_obligations(req)
    assert [c.text for c in claims] == ['Предусмотреть насос Н-1.', 'Предусмотреть датчик Д-1.']
    assert len({c.id for c in claims}) == 2
    assert all(c.context == req.text for c in claims)
    assert [c.id for c in build_obligations(req)] == [c.id for c in claims]


def test_conditional_and_alternative_prescriptions_stay_together():
    for text in ('Предусмотреть насос Н-1 или насос Н-2.',
                 'Предусмотреть насос Н-1. При отказе предусмотреть насос Н-2.'):
        assert len(build_obligations(requirement(text))) == 1
