"""Official registry verification: mocked HTTP; never depends on live website."""
from datetime import datetime, timezone
from io import BytesIO

import httpx
import pytest

from app.documents.parser import ExtractedBlock
from app.normatives.registry import (
    RegistryError, RegistryResult, RosstandartClient, detail_path, parse_detail, parse_search, standard_kind,
)

OFFICIAL_ID = "ddd080ed-1dd3-41bd-8cf7-f55a18dc2c5e"
CARD_URL = f"https://protect.gost.ru/gost/details/{OFFICIAL_ID}"
SP_ID = "278f4ffa-b29b-4733-b8ac-d9a5ff3775cc"
SP_CARD_URL = f"https://protect.gost.ru/sp/details/{SP_ID}"


def card(code="ГОСТ 29322-92", status="Заменен", replacement="ГОСТ 29322-2014"):
    return f"""
    <html><body><h1>{code}</h1>
    <div>Стандартные напряжения</div><span>{status}</span>
    <h3>Основные сведения</h3>
    <div>Обозначение</div><span>{code}</span>
    <div>Полное обозначение</div><span>{code}</span>
    <div>Заглавие на русском языке</div><span>Стандартные напряжения</span>
    <h3>Ссылочные данные</h3>
    <div>Обозначение заменяющего</div><span>{replacement}</span>
    </body></html>"""


def test_parse_official_card_and_status():
    result = parse_detail(card(), "ГОСТ 29322-92", CARD_URL)
    assert result.status == "obsolete"
    assert result.registry_status == "Заменен"
    assert result.replacement == "ГОСТ 29322-2014"
    assert result.title == "Стандартные напряжения"
    assert result.checked_at
    active = parse_detail(card(status="Действует", replacement="-"), "ГОСТ 29322-92", CARD_URL)
    assert active.status == "active"
    assert active.replacement is None


@pytest.mark.parametrize("code,suffix,status,replacement", [
    ("ГОСТ 29322-92", "МЭК 38-83", "Заменен", "ГОСТ 29322-2014"),
    ("ГОСТ 29322-2014", "IEC 60038:2009", "Действует", "-"),
    ("ГОСТ Р 1.0-2020", "ISO 9001:2015", "Действует", "-"),
])
def test_full_gost_designation_with_international_reference(code, suffix, status, replacement):
    html = card(code=code, status=status, replacement=replacement).replace(
        f"<div>Полное обозначение</div><span>{code}</span>",
        f"<div>Полное обозначение</div><span>{code} ({suffix})</span>",
    )
    result = parse_detail(html, code, CARD_URL)
    assert result.status == ("obsolete" if status == "Заменен" else "active")
    assert result.replacement == (replacement if replacement != "-" else None)


@pytest.mark.parametrize("full", [
    "ГОСТ 29322-2014 (IEC 60038:2009)",
    "ГОСТ 29322-92 (ГОСТ 29322-2014)",
    "ГОСТ 29322-92 (IEC 60038:2009) ГОСТ 29322-2014",
    "ГОСТ 29322-920 (МЭК 38-83)",
])
def test_full_designation_rejects_conflicting_domestic_editions(full):
    html = card().replace(
        "<div>Полное обозначение</div><span>ГОСТ 29322-92</span>",
        f"<div>Полное обозначение</div><span>{full}</span>",
    )
    with pytest.raises(RegistryError):
        parse_detail(html, "ГОСТ 29322-92", CARD_URL)


def test_wrong_short_designation_cannot_be_overridden_by_full():
    html = card().replace(
        "<div>Обозначение</div><span>ГОСТ 29322-92</span>",
        "<div>Обозначение</div><span>ГОСТ 29322-2014</span>",
    )
    with pytest.raises(RegistryError):
        parse_detail(html, "ГОСТ 29322-92", CARD_URL)


def test_exact_official_lookup_and_host_safety():
    seen = []

    def respond(request):
        seen.append(str(request.url))
        assert request.url.host == "protect.gost.ru"
        if request.url.path == "/gost":
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                text=f'<a href="/gost/details/{OFFICIAL_ID}">ГОСТ 29322-92</a>'
                     f'<a href="/gost/details/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa">ГОСТ 29322-2014</a>')
        assert request.url.path == f"/gost/details/{OFFICIAL_ID}"
        return httpx.Response(200, headers={"content-type": "text/html"},
                              text=card())

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        service = RosstandartClient(http_client=client)
        found = service.lookup("ГОСТ 29322—92")
        assert found.status == "obsolete"
        assert found.source_url == CARD_URL
        assert len(seen) == 2
        assert "search=" in seen[0]
        direct = service.lookup("ГОСТ 29322-92", source_url=CARD_URL)
        assert direct.status == "obsolete"
        assert len(seen) == 3

        ignored = service.lookup("ГОСТ 29322-92", source_url="https://evil.invalid/private")
        assert ignored.status == "obsolete"
        assert all("evil.invalid" not in item for item in seen)

    assert detail_path(CARD_URL) == f"/gost/details/{OFFICIAL_ID}"
    assert detail_path("http://protect.gost.ru/gost/details/" + OFFICIAL_ID) is None
    assert detail_path("https://protect.gost.ru.evil.invalid/gost/details/" + OFFICIAL_ID) is None
    assert parse_search(f'<a href="/gost/details/{OFFICIAL_ID}">ГОСТ 29322-2014</a>', "ГОСТ 29322-92") is None


def test_unknown_status_or_wrong_card_never_claims_obsolete():
    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/html"},
                              text=card(code="ГОСТ 29322-2014"))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        item = RosstandartClient(http_client=client).lookup("ГОСТ 29322-92", source_url=CARD_URL)
        assert item.status == "unknown"
        assert item.reason == "official_verification_unavailable"

    def failed(request):
        return httpx.Response(503, headers={"content-type": "text/html"}, text="offline")
    with httpx.Client(transport=httpx.MockTransport(failed)) as client:
        item = RosstandartClient(http_client=client).lookup("ГОСТ 29322-92")
        assert item.status == "unknown"
        assert not item.source_url

    assert RosstandartClient().lookup("IEC 61000-4-30:2008").status == "unknown"
    assert RosstandartClient().lookup("ГОСТ 29322").reason == "unsupported_or_incomplete_designation"


def sp_card(code="СП 48.13330.2019", status="Действует", replacement="-",
            replaced="СП 48.13330.2011"):
    """Mirror the real /sp/details layout, including the breadcrumb code."""
    return f"""
    <html><body>
    <nav><span>{code}</span></nav>
    <h1>{code}</h1>
    <p>Организация строительства</p>
    <p>Organization of construction</p>
    <span>{status}</span>
    <h3>Основные сведения</h3>
    <div>Обозначение</div><p>{code}</p>
    <div>Заглавие на русском языке</div><p>Организация строительства</p>
    <h3>Ссылочные данные</h3>
    <div>Обозначение заменяемого(ых)</div><p>{replaced}</p>
    <div>Обозначение заменяющего</div><p>{replacement}</p>
    </body></html>"""


def test_parse_sp_card_and_exact_section_routing():
    active = parse_detail(sp_card(), "СП 48.13330.2019", SP_CARD_URL)
    assert active.status == "active"
    assert active.registry_status == "Действует"
    assert active.title == "Организация строительства"
    assert active.replacement is None
    assert active.checked_at

    obsolete = parse_detail(
        sp_card(code="СП 48.13330.2011", status="Заменен",
                replacement="СП 48.13330.2019"),
        "СП 48.13330.2011", SP_CARD_URL)
    assert obsolete.status == "obsolete"
    assert obsolete.replacement == "СП 48.13330.2019"

    assert standard_kind("СП 48.13330.2019") == "sp"
    assert standard_kind("СП 48.13330") is None
    assert standard_kind("ГОСТ 29322-92") == "gost"
    assert detail_path(SP_CARD_URL) == f"/sp/details/{SP_ID}"
    assert detail_path("https://protect.gost.ru/tr/details/" + SP_ID) is None
    assert parse_search(
        f'<a href="/sp/details/{SP_ID}">СП 48.13330.2019</a>', "СП 48.13330.2011"
    ) is None


def test_sp_lookup_uses_sp_section_and_ignores_foreign_hint():
    seen = []

    def respond(request):
        seen.append(str(request.url))
        assert request.url.host == "protect.gost.ru"
        if request.url.path == "/sp":
            assert request.url.params["search"] == "СП 48.13330.2011"
            return httpx.Response(
                200, headers={"content-type": "text/html; charset=utf-8"},
                text=f'<a href="/sp/details/{SP_ID}">СП 48.13330.2011</a>')
        assert request.url.path == f"/sp/details/{SP_ID}"
        return httpx.Response(
            200, headers={"content-type": "text/html"},
            text=sp_card(code="СП 48.13330.2011", status="Заменен",
                         replacement="СП 48.13330.2019"))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        service = RosstandartClient(http_client=client)
        found = service.lookup("СП 48.13330.2011")
        assert found.status == "obsolete"
        assert found.replacement == "СП 48.13330.2019"
        assert found.source_url == SP_CARD_URL
        assert len(seen) == 2
        assert all("/sp" in url for url in seen)

        # A saved GOST card URL must not be reused for an SP designation.
        direct = service.lookup("СП 48.13330.2011", source_url=CARD_URL)
        assert direct.status == "obsolete"
        assert len(seen) == 4
        assert all("/sp" in url for url in seen[2:])


def make_sp_document(client, monkeypatch):
    monkeypatch.setattr(
        "app.documents.router.extract_blocks",
        lambda data, suffix: [ExtractedBlock(
            7, 0, "2 Нормативные ссылки\nСП 48.13330.2011 Организация строительства")],
    )
    project = client.post("/api/v1/projects", json={"name": "SP verification"}).json()
    uploaded = client.post(
        f"/api/v1/projects/{project['id']}/documents",
        data={"kind": "other"},
        files={"file": ("sp.pdf", BytesIO(b"fake pdf"), "application/pdf")},
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]
    fragment = client.get(f"/api/v1/documents/{document_id}/fragments").json()[0]
    saved = client.post(f"/api/v1/documents/{document_id}/facts", json={
        "fact_type": "normative_reference",
        "value": {"code": "СП 48.13330.2011", "reference_kind": "normative"},
        "evidence": [{"fragment_id": fragment["id"], "quote": "СП 48.13330.2011"}],
    })
    assert saved.status_code == 201, saved.text
    assert client.post(f"/api/v1/documents/{document_id}/extract-facts").status_code == 200
    return project["id"], document_id


def test_obsolete_sp_creates_traceable_finding(client, monkeypatch):
    project_id, document_id = make_sp_document(client, monkeypatch)

    def lookup(self, code, source_url=None):
        assert code == "СП 48.13330.2011"
        return RegistryResult(
            code=code, status="obsolete", registry_status="Заменен",
            title="Организация строительства", replacement="СП 48.13330.2019",
            source_url=SP_CARD_URL, checked_at=datetime.now(timezone.utc))

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", lookup)
    response = client.post(f"/api/v1/documents/{document_id}/check-normatives")
    assert response.status_code == 200, response.text
    report = response.json()
    item = next(row for row in report["checked"] if row["code"] == "СП 48.13330.2011")
    assert item["status"] == "obsolete"
    assert item["registry_kind"] == "sp"
    assert item["replacement"] == "СП 48.13330.2019"
    assert item["source_url"] == SP_CARD_URL
    assert item["pages"] == [7]
    assert report["findings_created"] == 1

    findings = client.get(f"/api/v1/projects/{project_id}/findings").json()
    assert len(findings) == 1
    assert findings[0]["evidence"][0]["quote"] == "СП 48.13330.2011"
    assert SP_CARD_URL in findings[0]["explanation"]

    registry = client.get("/api/v1/normatives").json()
    saved = next(row for row in registry if row["code"] == "СП 48.13330.2011")
    assert saved["status"] == "obsolete"
    assert saved["replacement"] == "СП 48.13330.2019"

    again = client.post(f"/api/v1/documents/{document_id}/check-normatives")
    assert again.status_code == 200
    assert again.json()["findings_created"] == 0
    assert again.json()["findings_already_existing"] == 1


def make_document(client, monkeypatch):
    monkeypatch.setattr(
        "app.documents.router.extract_blocks",
        lambda data, suffix: [
            ExtractedBlock(4, 0, "2 Нормативные ссылки\nГОСТ 29322—92 Стандартные напряжения"),
            ExtractedBlock(5, 0, "Согласно ГОСТ 30804.4.30—2013 измеряют параметры"),
            ExtractedBlock(19, 0, "Библиография IEC 61000-4-30:2008"),
        ],
    )
    project = client.post("/api/v1/projects", json={"name": "Test official verification"}).json()
    uploaded = client.post(f"/api/v1/projects/{project['id']}/documents",
        data={"kind": "other"}, files={"file": ("standard.pdf", BytesIO(b"fake pdf"), "application/pdf")})
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]
    fragments = client.get(f"/api/v1/documents/{document_id}/fragments").json()
    for code, page, quote, role in [
        ("ГОСТ 29322-92", 4, "ГОСТ 29322—92", "normative"),
        ("ГОСТ 30804.4.30-2013", 5, "ГОСТ 30804.4.30—2013", "normative"),
        ("IEC 61000-4-30:2008", 19, "IEC 61000-4-30:2008", "informative"),
    ]:
        frag = next(f for f in fragments if f["page"] == page)
        saved = client.post(f"/api/v1/documents/{document_id}/facts", json={
            "fact_type": "normative_reference",
            "value": {"code": code, "reference_kind": role},
            "evidence": [{"fragment_id": frag["id"], "quote": quote}],
        })
        assert saved.status_code == 201, saved.text
    # Existing manual facts cover all candidates; completion is recorded by
    # the actual extraction endpoint without calling an external provider.
    assert client.post(f"/api/v1/documents/{document_id}/extract-facts").status_code == 200
    return project["id"], document_id


def test_report_registry_persistence_findings_and_idempotency(client, monkeypatch):
    project_id, document_id = make_document(client, monkeypatch)
    calls = []

    def fake_lookup(self, code, source_url=None):
        calls.append((code, source_url))
        if code == "ГОСТ 29322-92":
            return RegistryResult(
                code=code, status="obsolete", registry_status="Заменен",
                title="Стандартные напряжения", replacement="ГОСТ 29322-2014",
                source_url=CARD_URL, checked_at=datetime.now(timezone.utc))
        if code == "ГОСТ 30804.4.30-2013":
            return RegistryResult(
                code=code, status="active", registry_status="Действует",
                title="Методы измерения", source_url=(
                    "https://protect.gost.ru/gost/details/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
                checked_at=datetime.now(timezone.utc))
        return RegistryResult(code=code, reason="unsupported_or_incomplete_designation")

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", fake_lookup)
    url = f"/api/v1/documents/{document_id}/check-normatives"
    response = client.post(url)
    assert response.status_code == 200, response.text
    report = response.json()
    # The manually stored IEC fact must not reach verification or statistics.
    assert (report["total"], report["active"], report["obsolete"], report["unknown"]) == (2, 1, 1, 0)
    assert report["findings_created"] == 1
    assert all(not x["code"].startswith(("IEC", "EN")) for x in report["checked"])
    reference = next(x for x in report["checked"] if x["code"] == "ГОСТ 29322-92")
    assert reference["source_url"] == CARD_URL
    assert reference["replacement"] == "ГОСТ 29322-2014"
    assert reference["pages"] == [4]

    findings = client.get(f"/api/v1/projects/{project_id}/findings").json()
    assert len(findings) == 1
    assert findings[0]["type"] == "obsolete_normative"
    assert findings[0]["severity"] == "warning"
    assert findings[0]["evidence"][0]["quote"] == "ГОСТ 29322—92"
    assert findings[0]["evidence"][0]["page"] == 4
    assert CARD_URL in findings[0]["explanation"]

    registry = client.get("/api/v1/normatives").json()
    assert {item["code"] for item in registry} == {
        "ГОСТ 29322-92", "ГОСТ 30804.4.30-2013"}
    assert next(x for x in registry if x["code"] == "ГОСТ 29322-92")["replacement"] == "ГОСТ 29322-2014"

    again = client.post(url)
    assert again.status_code == 200, again.text
    assert again.json()["findings_created"] == 0
    assert again.json()["findings_already_existing"] == 1
    assert len(client.get(f"/api/v1/projects/{project_id}/findings").json()) == 1
    # Default recheck is offline/local-first. Only refresh explicitly reuses
    # the saved official card URL as a lookup hint.
    assert not any(source == CARD_URL for _, source in calls)
    refreshed = client.post(url + "?refresh=true")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["findings_created"] == 0
    assert refreshed.json()["findings_already_existing"] == 1
    assert any(source == CARD_URL for _, source in calls)
    assert client.post("/api/v1/documents/unknown/check-normatives").status_code == 404

    approved = client.patch(f"/api/v1/findings/{findings[0]['id']}/review",
                           json={"review_status": "accepted"})
    assert approved.status_code == 200
    assert client.post(f"/api/v1/projects/{project_id}/approve").status_code == 200
    assert client.post(url).status_code == 409


def test_manual_iec_registry_entry_is_rejected(client):
    response = client.post("/api/v1/normatives", json={
        "code": "IEC 61000-4-30:2008", "title": "Foreign standard",
        "status": "unknown",
    })
    assert response.status_code == 422
    assert "IEC" in response.json()["detail"]


def test_local_registry_used_during_official_outage(client, monkeypatch):
    project_id, document_id = make_document(client, monkeypatch)
    manual = client.post("/api/v1/normatives", json={
        "code": "ГОСТ 29322-92", "title": "Локальный стандарт",
        "status": "obsolete", "replacement": "ГОСТ 29322-2014",
        "source_url": CARD_URL,
    })
    assert manual.status_code == 201

    calls = []
    def unknown(self, code, source_url=None):
        calls.append(code)
        return RegistryResult(code=code, reason="official_verification_unavailable")
    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", unknown)
    response = client.post(f"/api/v1/documents/{document_id}/check-normatives")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["unknown"] == 1
    assert result["obsolete"] == 1
    assert result["findings_created"] == 1
    item = next(x for x in result["checked"] if x["code"] == "ГОСТ 29322-92")
    assert item["source"] == "local"
    assert item["checked_at"] is None
    assert item["reason"] == "local_registry_hit"
    assert "ГОСТ 29322-92" not in calls
    finding = client.get(f"/api/v1/projects/{project_id}/findings").json()[0]
    assert "локальному реестру" in finding["explanation"]


def test_cancelled_standard_without_replacement_has_specific_guidance(client, monkeypatch):
    project_id, doc_id = make_document(client, monkeypatch)

    def lookup(self, code, source_url=None):
        if code == "ГОСТ 29322-92":
            return RegistryResult(
                code=code, status="obsolete", registry_status="Отменен",
                replacement=None, title="Стандартные напряжения",
                source_url=CARD_URL, checked_at=datetime.now(timezone.utc))
        return RegistryResult(code=code, reason="unsupported_or_incomplete_designation")

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", lookup)
    response = client.post(f"/api/v1/documents/{doc_id}/check-normatives")
    assert response.status_code == 200, response.text
    findings = client.get(f"/api/v1/projects/{project_id}/findings").json()
    assert len(findings) == 1
    guidance = findings[0]["suggested_action"]
    assert "замена не указана" in guidance
    assert "Определите действующий нормативный документ" in guidance
    assert "применимость заменяющего стандарта" not in guidance


def test_large_document_verifies_all_standards_in_bounded_batches(client, monkeypatch):
    """More than 50 references must be checked fully, without an HTTP 413."""
    codes = [f"ГОСТ {41000 + index}-2024" for index in range(53)]
    monkeypatch.setattr(
        "app.documents.router.extract_blocks",
        lambda data, suffix: [ExtractedBlock(
            2, 0, "Нормативные ссылки: " + ", ".join(codes),
        )],
    )
    project = client.post("/api/v1/projects", json={"name": "Большой нормативный документ"}).json()
    uploaded = client.post(
        f"/api/v1/projects/{project['id']}/documents",
        data={"kind": "other"},
        files={"file": ("bulk.pdf", BytesIO(b"fake pdf"), "application/pdf")},
    )
    assert uploaded.status_code == 201, uploaded.text
    doc_id = uploaded.json()["id"]
    fragment = client.get(f"/api/v1/documents/{doc_id}/fragments").json()[0]
    for code in codes:
        saved = client.post(f"/api/v1/documents/{doc_id}/facts", json={
            "fact_type": "normative_reference",
            "value": {"code": code, "reference_kind": "normative"},
            "evidence": [{"fragment_id": fragment["id"], "quote": code}],
        })
        assert saved.status_code == 201, saved.text

    called = []

    def lookup(self, code, source_url=None):
        called.append(code)
        if code == codes[7]:
            return RegistryResult(
                code=code, status="obsolete", registry_status="Заменен",
                replacement="ГОСТ 41007-2025", source_url=CARD_URL,
                checked_at=datetime.now(timezone.utc),
            )
        return RegistryResult(code=code, reason="official_verification_unavailable")

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", lookup)
    url = f"/api/v1/documents/{doc_id}/check-normatives"

    assert client.post(url + "?limit=0").status_code == 422
    assert client.post(url + "?limit=11").status_code == 422
    assert client.post(url + "?offset=-1").status_code == 422

    offset = 0
    checked = []
    created = 0
    while True:
        result = client.post(f"{url}?offset={offset}&limit=5")
        assert result.status_code == 200, result.text
        batch = result.json()
        assert batch["document_total"] == len(codes)
        assert batch["offset"] == offset
        assert batch["total"] == len(batch["checked"])
        assert batch["total"] <= 5
        checked.extend(batch["checked"])
        created += batch["findings_created"]
        if batch["next_offset"] is None:
            break
        assert batch["next_offset"] == offset + batch["total"]
        offset = batch["next_offset"]

    assert len(checked) == len(codes)
    assert {item["code"] for item in checked} == set(codes)
    assert sorted(called) == sorted(codes)
    assert created == 1
    findings = client.get(f"/api/v1/projects/{project['id']}/findings").json()
    assert len(findings) == 1
    assert findings[0]["evidence"][0]["quote"] == codes[7]
    assert findings[0]["evidence"][0]["page"] == 2

    # Repeating a previously committed batch does not create duplicate findings.
    obsolete_offset = sorted(codes).index(codes[7])
    repeated = client.post(f"{url}?offset={obsolete_offset}&limit=1")
    assert repeated.status_code == 200
    assert repeated.json()["findings_created"] == 0
    assert repeated.json()["findings_already_existing"] == 1
    assert len(client.get(f"/api/v1/projects/{project['id']}/findings").json()) == 1

    # A direct request without query params is a safe first batch, not a 413.
    default = client.post(url)
    assert default.status_code == 200
    assert default.json()["total"] == 5
    assert default.json()["document_total"] == 53
    assert default.json()["next_offset"] == 5

    empty = client.post(f"{url}?offset=999&limit=5")
    assert empty.status_code == 200
    assert empty.json()["total"] == 0
    assert empty.json()["document_total"] == 53
    assert empty.json()["next_offset"] is None

    expert = client.get(f"/api/v1/projects/{project['id']}/normative-report").json()
    assert expert["total"] == 53
    assert expert["requires_attention"] == 1
    assert expert["unverified"] == 52



def test_local_first_refresh_provenance_and_manual_edits(client, monkeypatch):
    """Manual statuses stay attributed to local data, and refresh is explicit."""
    project_id, document_id = make_document(client, monkeypatch)
    created = client.post("/api/v1/normatives", json={
        "code": "ГОСТ 29322-92", "title": "Введён вручную",
        "status": "obsolete", "replacement": "ГОСТ 29322-2014",
        "source_url": CARD_URL,
    })
    assert created.status_code == 201, created.text
    normative_id = created.json()["id"]

    def unavailable(self, code, source_url=None):
        return RegistryResult(code=code, reason="official_verification_unavailable")

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", unavailable)
    url = f"/api/v1/documents/{document_id}/check-normatives"
    initial = client.post(url)
    assert initial.status_code == 200, initial.text
    item = next(item for item in initial.json()["checked"] if item["code"] == "ГОСТ 29322-92")
    assert item["status"] == "obsolete"
    assert item["source"] == "local"
    assert item["checked_at"] is None
    assert item["reason"] == "local_registry_hit"

    def official(self, code, source_url=None):
        if code == "ГОСТ 29322-92":
            return RegistryResult(
                code=code, status="obsolete", registry_status="Заменен",
                title="Стандартные напряжения", replacement="ГОСТ 29322-2014",
                source_url=CARD_URL, checked_at=datetime.now(timezone.utc),
            )
        return RegistryResult(code=code, reason="official_verification_unavailable")

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", official)
    verified = client.post(url + "?refresh=true")
    assert verified.status_code == 200, verified.text
    result = next(item for item in verified.json()["checked"] if item["code"] == "ГОСТ 29322-92")
    assert result["source"] == "rosstandart"
    assert result["status"] == "obsolete"
    assert result["checked_at"]

    cached = client.get("/api/v1/normatives", params={"search": "29322"}).json()
    local = next(item for item in cached if item["id"] == normative_id)
    assert local["registry_status"] == "Заменен"
    assert local["checked_at"]
    report = client.get(f"/api/v1/projects/{project_id}/normative-report").json()
    row = next(item for item in report["items"] if item["code"] == "ГОСТ 29322-92")
    assert row["source"] == "rosstandart"

    edited = client.patch(f"/api/v1/normatives/{normative_id}", json={"status": "active"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["checked_at"] is None
    assert edited.json()["registry_status"] is None

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", unavailable)
    fallback = client.post(url + "?refresh=true")
    assert fallback.status_code == 200, fallback.text
    item = next(item for item in fallback.json()["checked"] if item["code"] == "ГОСТ 29322-92")
    assert item["status"] == "active"
    assert item["source"] == "local"
    assert item["checked_at"] is None
    assert item["reason"] == "refresh_failed_local_fallback"
    assert client.get(f"/api/v1/projects/{project_id}/findings").status_code == 200



def test_single_code_checks_do_not_touch_other_references(client, monkeypatch):
    project_id, document_id = make_document(client, monkeypatch)
    calls = []

    def official(self, code, source_url=None):
        calls.append(code)
        return RegistryResult(code=code, status="active", registry_status="Действует",
                              source_url=CARD_URL, checked_at=datetime.now(timezone.utc))

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", official)
    url = f"/api/v1/documents/{document_id}/check-normatives"
    initial = client.post(url)
    assert initial.status_code == 200, initial.text
    calls.clear()
    before = client.get(f"/api/v1/projects/{project_id}/normative-report").json()
    response = client.post(url, params={"code": "ГОСТ 29322—92"})
    assert response.status_code == 200, response.text
    assert response.json()["document_total"] == response.json()["total"] == 1
    assert calls == ["ГОСТ 29322-92"]
    after = client.get(f"/api/v1/projects/{project_id}/normative-report").json()
    untouched = "ГОСТ 30804.4.30-2013"
    assert next(x for x in before["items"] if x["code"] == untouched) == next(
        x for x in after["items"] if x["code"] == untouched)
    calls.clear()
    assert client.post(url, params={"code": "ГОСТ 29322-2014"}).status_code == 404
    assert not calls
    response = client.post("/api/v1/normatives/check-code", params={"code": "ГОСТ 29322-2014"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "active"
    assert calls == ["ГОСТ 29322-2014"]
    assert client.get("/api/v1/normatives", params={"search": "29322-2014"}).json()[0]["checked_at"]
    # Checking a proposed replacement never invents a mention in the document.
    assert client.get(f"/api/v1/projects/{project_id}/normative-report").json()["items"] == after["items"]


def test_manual_replacement_edit_invalidates_confirmation_without_network(client, monkeypatch):
    calls = []

    def official(self, code, source_url=None):
        calls.append(code)
        return RegistryResult(code=code, status="obsolete", registry_status="Заменен",
                              replacement="ГОСТ 29322-2014", source_url=CARD_URL,
                              checked_at=datetime.now(timezone.utc))

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", official)
    checked = client.post("/api/v1/normatives/check-code", params={"code": "ГОСТ 29322-92"})
    assert checked.status_code == 200, checked.text
    item = client.get("/api/v1/normatives", params={"search": "29322-92"}).json()[0]
    calls.clear()
    edited = client.patch(f"/api/v1/normatives/{item['id']}",
                          json={"replacement": "ГОСТ 29322-2025"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["checked_at"] is None
    assert edited.json()["registry_status"] is None
    assert not calls


def test_document_reference_preview_and_official_check_ignore_unrelated_registry_entries(client, monkeypatch):
    _, document_id = make_document(client, monkeypatch)
    unrelated = "ГОСТ 32144-2013"
    replacement = "ГОСТ 29322-2014"
    for code in (unrelated, replacement):
        result = client.post("/api/v1/normatives", json={
            "code": code, "title": code, "status": "active",
        })
        assert result.status_code == 201, result.text
    calls = []

    def official(self, code, source_url=None):
        calls.append(code)
        return RegistryResult(code=code, status="active", registry_status="Действует",
                              source_url=CARD_URL, checked_at=datetime.now(timezone.utc))

    monkeypatch.setattr("app.normatives.registry.RosstandartClient.lookup", official)
    base = f"/api/v1/documents/{document_id}"
    before = {item["code"]: item for item in client.get("/api/v1/normatives").json()}
    preview = client.get(base + "/normative-references")
    assert preview.status_code == 200, preview.text
    expected = ["ГОСТ 29322-92", "ГОСТ 30804.4.30-2013"]
    assert preview.json() == {
        "document_id": document_id, "codes": expected, "official_codes": expected,
    }
    assert calls == []
    assert client.get("/api/v1/documents/unknown/normative-references").status_code == 404

    # Exercise bounded document batches, not a bulk refresh of the registry.
    for offset in range(2):
        report = client.post(base + "/check-normatives",
                             params={"refresh": True, "limit": 1, "offset": offset})
        assert report.status_code == 200, report.text
        assert report.json()["document_total"] == len(expected)
        assert [row["code"] for row in report.json()["checked"]] == expected[offset:offset+1]
    assert calls == expected
    after = {item["code"]: item for item in client.get("/api/v1/normatives").json()}
    assert after[unrelated] == before[unrelated]
    assert after[replacement] == before[replacement]
