"""Integration regression guards for SP verification."""
from types import SimpleNamespace
import httpx
from app.normatives.extraction import find_candidates, normalize_code
from app.normatives.registry import RosstandartClient, parse_search, standard_kind
from app.normatives.verification import is_ignored_legacy_finding

SP = "СП 48.13330.2019"
ID = "278f4ffa-b29b-4733-b8ac-d9a5ff3775cc"

def test_sp_requires_full_edition_and_normalizes_typographic_separators():
    assert standard_kind("СП 48.13330") is None
    assert standard_kind("СП 48.13330.1") is None
    assert standard_kind("СП 48.13330—2019") == "sp"
    assert normalize_code("СП 48.13330 . 2019") == SP
    assert normalize_code("СП 48.13330—2019") == SP
    assert standard_kind("ГОСТ 29322-92") == "gost"

def test_sp_exact_quote_includes_full_hyphenated_year():
    source = "См. СП 48.13330—2019 Организация строительства."
    fragment = SimpleNamespace(id="f", page=1, position=0, text=source)
    chunk = SimpleNamespace(sources=[SimpleNamespace(fragment=fragment)])
    candidates, _ = find_candidates([chunk])
    assert len(candidates) == 1
    assert candidates[0]["quote"] == "СП 48.13330—2019"
    assert candidates[0]["code"] == SP
    assert candidates[0]["quote"] in source

def test_exact_sp_search_never_crosses_registry_sections():
    wrong = f'<a href="/gost/details/{ID}">{SP}</a>'
    good = f'<a href="/sp/details/{ID}">{SP}</a>'
    assert parse_search(wrong, SP) is None
    assert parse_search(wrong + good, SP) == f"/sp/details/{ID}"
    assert parse_search(good, "СП 48.13330") is None

def test_partial_or_wrong_section_cannot_trigger_detail_fetch():
    calls = []
    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(200, headers={"content-type":"text/html"},
                              text=f'<a href="/gost/details/{ID}">{SP}</a>')
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        service = RosstandartClient(http)
        assert service.lookup("СП 48.13330.1").status == "unknown"
        assert not calls
        assert service.lookup(SP).status == "unknown"
        assert calls == ["/sp"]

def test_legacy_filter_does_not_discard_mixed_or_non_normative_findings():
    def finding(*codes, module="normatives"):
        return SimpleNamespace(module=module, type="obsolete_normative",
                               evidence=[{"normative_code": code} for code in codes])
    assert is_ignored_legacy_finding(finding("IEC 61000-4-30:2008", "EN 12464-1:2011"))
    assert not is_ignored_legacy_finding(finding("IEC 61000-4-30:2008", SP))
    assert not is_ignored_legacy_finding(finding("ГОСТ IEC 60079-0-2011"))
    assert not is_ignored_legacy_finding(finding("IEC 61000-4-30:2008", module="requirements"))
    assert not is_ignored_legacy_finding(finding())
