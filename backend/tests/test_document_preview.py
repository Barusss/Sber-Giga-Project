import base64
from types import SimpleNamespace

import fitz
import pytest

from app.core.config import settings
from app.documents import preview


def make_pdf(path, repeated=False):
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72, 100), "Power 150 kW")
        page = pdf.new_page()
        page.insert_text((72, 100), "Power 150 kW" if repeated else "Power 250 kW")
        pdf.save(path)


def test_native_preview_and_navigation(tmp_path):
    path = tmp_path / "source.pdf"
    make_pdf(path)
    fragment = SimpleNamespace(page=2, bbox=[60, 75, 200, 115], extraction_method="text")
    result = preview.render_preview(path, fragment, preview.PreviewRequest(quote="250 kW"))
    assert result["page"] == result["anchor_page"] == 2
    assert result["highlight"] == "quote"
    assert all(0 <= v <= 1 for box in result["rectangles"] for v in box)
    assert base64.b64decode(result["image"]).startswith(b"\x89PNG")
    other = preview.render_preview(path, fragment, preview.PreviewRequest(quote="250 kW", page=1))
    assert other["page"] == 1 and other["rectangles"] == []


def test_scan_marks_region_not_literal_quote(tmp_path):
    path = tmp_path / "scan.pdf"
    # Raster-only PDF, equivalent to a scan. No native text exists.
    native = tmp_path / "native.pdf"
    make_pdf(native)
    with fitz.open(native) as source, fitz.open() as scanned:
        original = source[0]
        page = scanned.new_page(width=original.rect.width, height=original.rect.height)
        page.insert_image(page.rect, pixmap=original.get_pixmap())
        scanned.save(path)
        assert not page.get_text().strip()
    fragment = SimpleNamespace(page=1, bbox=[60, 75, 200, 115], extraction_method="ocr")
    result = preview.render_preview(path, fragment, preview.PreviewRequest(quote="250 kW"))
    assert result["highlight"] == "fragment"
    assert result["rectangles"]
    fragment.bbox = [0, 0, 99999, 99999]
    assert preview.render_preview(path, fragment, preview.PreviewRequest())["highlight"] == "none"


@pytest.mark.parametrize("repeated", [False, True])
def test_docx_uses_rendered_pages_not_logical_page(tmp_path, monkeypatch, repeated):
    pdf = tmp_path / "rendered.pdf"
    make_pdf(pdf, repeated=repeated)
    original = tmp_path / "source.docx"
    original.write_bytes(b"fixture")
    monkeypatch.setattr(preview, "_converted_docx", lambda *args: pdf.read_bytes())
    fragment = SimpleNamespace(page=1, bbox=None, extraction_method="text")
    quote = "150 kW" if repeated else "250 kW"
    result = preview.render_preview(original, fragment, preview.PreviewRequest(quote=quote))
    assert result["converted"]
    if repeated:
        assert result["anchor_page"] is None and not result["rectangles"]
    else:
        assert result["anchor_page"] == 2 and result["highlight"] == "quote"


def test_preview_endpoint_bound_to_uploaded_document(client, monkeypatch, tmp_path):
    root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "upload_dir", root)
    path = tmp_path / "source.pdf"
    make_pdf(path)
    # Enough text for the native parser, without any OCR or model calls.
    from app.documents.parser import ExtractedBlock
    monkeypatch.setattr("app.documents.router.extract_blocks", lambda *_: [
        ExtractedBlock(2, 0, "Power 250 kW", bbox=[60, 75, 200, 115])])
    project = client.post("/api/v1/projects", json={"name": "Preview"}).json()
    def upload():
        response = client.post(f"/api/v1/projects/{project['id']}/documents", data={"kind": "tu"},
                               files={"file": ("source.pdf", path.read_bytes(), "application/pdf")})
        assert response.status_code == 201, response.text
        doc = "/api/v1/documents/" + response.json()["id"]
        return doc, client.get(doc + "/fragments").json()[0]["id"]
    doc, fragment = upload()
    _, foreign = upload()
    response = client.post(doc + "/preview", json={"fragment_id": fragment, "quote": "250 kW"})
    assert response.status_code == 200 and response.json()["highlight"] == "quote"
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["filename"] == "source.pdf"
    assert client.post(doc + "/preview", json={"fragment_id": foreign}).status_code == 404
    assert client.post(doc + "/preview", json={"page": 3}).status_code == 422
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "other")
    assert client.post(doc + "/preview", json={}).status_code == 404
