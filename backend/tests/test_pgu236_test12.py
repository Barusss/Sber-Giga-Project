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


def test_reuse_confirmed_claim_only_if_selected_evidence_remains_valid():
    from app.requirements.coverage import retain_confirmed_coverage
    from test_grouped_coverage import case
    req, claims, evidence = case()
    previous = [{"obligation_id": claims[0].id, "status": "fulfilled",
                 "evidence_ids": ["e1"], "reasoning": "confirmed",
                 "model_covered": True, "model_object_consistent": True}]
    assert set(retain_confirmed_coverage(req, claims, evidence, previous)) == {claims[0].id}
    assert retain_confirmed_coverage(req, claims, [], previous) == {}


def test_multi_fragment_claim_exposes_each_literal_range_without_joining():
    from types import SimpleNamespace
    from app.requirements.evidence_ranges import add_review_catalog
    req = requirement("Предусмотреть насос Н-1\nс приводом 150 кВт.")
    req.sources = []
    fragments = {}
    for i, line in enumerate(req.text.splitlines()):
        fid = f"tu-{i}"
        req.sources.append({"fragment_id": fid, "page": i + 1, "start_offset": 0,
                            "end_offset": len(line), "text": line})
        fragments[fid] = SimpleNamespace(id=fid, document_id="tu", page=i+1,
                                         text=line, block_type="paragraph")
    obligation, = build_obligations(req)
    payload = {"tu_requirement": {}, "znp_candidates": [], "obligations": [{"id": obligation.id}]}
    catalog = add_review_catalog(payload, req, [], fragments, {"tu":"tu","znp":"znp"},
                                 candidate_field="znp_candidates", requirement_field="tu_requirement",
                                 obligation_ranges=True)
    assert [catalog[k].text for k in payload["obligations"][0]["range_ids"]] == req.text.splitlines()
