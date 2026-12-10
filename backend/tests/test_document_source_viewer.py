from io import BytesIO

from docx import Document as WordDocument

from app.core.config import settings


def test_source_viewer_reads_original_and_ordered_fragments(client, monkeypatch, tmp_path):
    root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "upload_dir", root)
    project = client.post("/api/v1/projects", json={"name": "Проверка источника"}).json()
    word = WordDocument()
    word.add_paragraph("Первое требование: 50 Гц.")
    word.add_paragraph("Второе требование: 55 Гц.")
    stream = BytesIO()
    word.save(stream)
    original = stream.getvalue()
    uploaded = client.post(
        f"/api/v1/projects/{project['id']}/documents", data={"kind": "tu"},
        files={"file": ("source.docx", original,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]
    path = f"/api/v1/documents/{document_id}"
    info = client.get(path).json()
    assert info["id"] == document_id
    assert info["filename"] == "source.docx"
    assert info["pagination_kind"] == "logical"
    assert "stored_path" not in info
    fragments = client.get(path + "/fragments").json()
    assert [f["text"] for f in fragments] == ["Первое требование: 50 Гц.", "Второе требование: 55 Гц."]
    assert all(f["document_id"] == document_id for f in fragments)

    response = client.get(path + "/original")
    assert response.status_code == 200
    assert response.content == original
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"

    # Existing storage records cannot expose files outside the configured upload directory.
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "other")
    assert client.get(path + "/original").status_code == 404
    monkeypatch.setattr(settings, "upload_dir", root)
    for file in root.glob("*.docx"):
        file.unlink()
    assert client.get(path + "/original").status_code == 404
    assert client.get(path + "/fragments").status_code == 200


def test_source_viewer_unknown_document(client):
    assert client.get("/api/v1/documents/unknown").status_code == 404
    assert client.get("/api/v1/documents/unknown/original").status_code == 404
