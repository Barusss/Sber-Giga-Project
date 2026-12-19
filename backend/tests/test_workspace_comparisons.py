"""Project workspace: multiple TU/ZnP pairs, immutable run history and deletion."""
import json
from io import BytesIO

from app.documents.parser import ExtractedBlock


def prepare(client, monkeypatch, tu_count=1, znp_count=1,
            znp_add_unclassified=False):
    def model(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        if "znp_atom" in payload or "znp_candidates" in payload:
            return {"links": [], "search_more": False}
        return {"atoms": []}

    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", model)

    def blocks(data, suffix):
        if data.startswith(b"tu"):
            return [ExtractedBlock(1, 0, "1.1. Предусмотреть максимальную мощность 150 кВт.")]
        znp = [ExtractedBlock(2, 0, "2.1. Предусмотрена максимальная мощность 150 кВт.")]
        if znp_add_unclassified:
            znp.extend([
                ExtractedBlock(
                    2, 1, "Приложение А. Перечень сокращений",
                    block_type="heading", section_path="Приложение А. Перечень сокращений",
                ),
                ExtractedBlock(
                    2, 2, "РЗА — релейная защита и автоматика",
                    block_type="table_row", section_path="Приложение А. Перечень сокращений",
                ),
            ])
        return znp

    monkeypatch.setattr("app.documents.router.extract_blocks", blocks)
    project = client.post("/api/v1/projects", json={"name": "Рабочий проект"}).json()
    ids = {"tu": [], "znp": []}
    for kind, count in (("tu", tu_count), ("znp", znp_count)):
        for number in range(count):
            response = client.post(
                f"/api/v1/projects/{project['id']}/documents",
                data={"kind": kind},
                files={"file": (
                    f"{kind}-{number}.pdf", BytesIO(kind.encode() + str(number).encode()), "application/pdf"
                )},
            )
            assert response.status_code == 201, response.text
            ids[kind].append(response.json()["id"])
    return project["id"], ids


def test_matrix_creates_many_pairs_without_duplicates(client, monkeypatch):
    project_id, ids = prepare(client, monkeypatch, tu_count=4, znp_count=5)
    pairs = [{"tu_document_id": tu, "znp_document_id": znp}
             for tu in ids["tu"] for znp in ids["znp"]][:12]
    url = f"/api/v1/projects/{project_id}/comparisons"
    created = client.post(url, json={"pairs": pairs})
    assert created.status_code == 201, created.text
    assert len(created.json()) == 12
    assert all(p["status"] == "queued" and p["run_count"] == 0 for p in created.json())
    duplicated = client.post(url, json={"pairs": pairs[:2]})
    assert duplicated.status_code == 201
    assert len(duplicated.json()) == 12
    assert len(client.get(url).json()) == 12


def test_run_history_and_deleting_one_snapshot(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    runs_url = f"{url}/{pair['id']}/runs"
    first = client.post(runs_url)
    assert first.status_code == 201, first.text
    first_id = first.json()["run"]["id"]
    assert first.json()["result"]["checked_requirements"]
    second = client.post(runs_url)
    assert second.status_code == 201, second.text
    second_id = second.json()["run"]["id"]
    assert second_id != first_id
    history = client.get(runs_url).json()
    assert len(history) == 2
    assert sum(run["is_current"] for run in history) == 1
    assert client.get(runs_url + "/" + first_id).json()["run"]["is_current"] is False
    forbidden = client.post(runs_url + "/" + first_id + "/confirm", json={
        "verification_id": first.json()["result"]["checked_requirements"][0]["id"],
        "status": "fulfilled", "comment": "старый",
    })
    assert forbidden.status_code == 409
    assert client.delete(runs_url + "/" + first_id).status_code == 204
    assert len(client.get(runs_url).json()) == 1
    assert client.get(url + "/" + pair["id"]).json()["current_run_id"] == second_id


def test_full_run_budget_guard_refuses_before_model_and_keeps_history(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    from app.core.config import settings

    # Simulate a larger source workload than this tiny API fixture.
    monkeypatch.setattr(
        "app.requirements.analysis.atomization_workload",
        lambda parents: {"total": len(parents), "eligible": 2},
    )
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 1)
    monkeypatch.setattr(settings, "requirements_llm_atomization_calls", 1)
    monkeypatch.setattr(settings, "requirements_semantic_atomization_enabled", True)

    def should_never_run(self, *, system_prompt, user_prompt):
        raise AssertionError("Budget preflight must run before DeepSeek")

    monkeypatch.setattr(
        "app.ai.deepseek.DeepSeekClient.complete_json", should_never_run,
    )

    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0],
        "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    runs_url = f"{url}/{pair['id']}/runs"

    response = client.post(runs_url)

    assert response.status_code == 422, response.text
    assert "Full TU/ZnP run blocked" in response.json()["detail"]
    assert "atomization_cap_below_eligible" in response.json()["detail"]
    assert client.get(runs_url).json() == []



def test_incomplete_coverage_saves_partial_snapshot(client, monkeypatch, storage_matching_stub):
    project_id, docs = prepare(client, monkeypatch)
    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", storage_matching_stub)

    def unchecked(requirement, obligation, evidence, ai):
        return {
            "obligation_id": obligation.id, "text": obligation.text,
            "status": "needs_review", "evidence_ids": [], "checked": False,
        }

    def incomplete_stage(phase, jobs, *args, **kwargs):
        if phase == "coverage":
            return {job.id: None for job in jobs}
        return original_stage(phase, jobs, *args, **kwargs)
    from app.requirements.znp_first import run_stage_jobs as original_stage
    monkeypatch.setattr("app.requirements.znp_first.run_stage_jobs", incomplete_stage)
    monkeypatch.setattr("app.requirements.znp_first.assess_coverage", unchecked)
    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    runs_url = f"{url}/{pair['id']}/runs"

    response = client.post(runs_url)

    assert response.status_code == 201, response.text
    result = response.json()["result"]
    assert result["trace_info"]["partial_result"]["coverage_unreviewed"] == 1
    assert result["trace_info"]["degraded"] is True
    assert result["checked_requirements"][0]["status"] == "needs_review"
    assert len(client.get(runs_url).json()) == 1


def test_review_updates_current_snapshot_and_preserves_previous(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    runs_url = f"{url}/{pair['id']}/runs"
    first = client.post(runs_url).json()
    second = client.post(runs_url).json()
    entry = second["result"]["checked_requirements"][0]
    response = client.post(runs_url + "/" + second["run"]["id"] + "/confirm", json={
        "verification_id": entry["id"], "status": "fulfilled", "comment": "Сверено инженером",
    })
    assert response.status_code == 200, response.text
    updated = response.json()["result"]["checked_requirements"][0]
    assert updated["is_confirmed_by_human"]
    assert updated["human_comment"] == "Сверено инженером"
    old = client.get(runs_url + "/" + first["run"]["id"]).json()
    assert not old["result"]["checked_requirements"][0]["is_confirmed_by_human"]


def test_deleting_pair_does_not_delete_documents(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    url = f"/api/v1/projects/{project_id}/comparisons"
    pairs = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()
    pair_id = pairs[0]["id"]
    client.post(url + "/" + pair_id + "/runs")
    assert client.delete(url + "/" + pair_id).status_code == 204
    assert client.get(url).json() == []
    assert client.get(url + "/" + pair_id).status_code == 404
    assert len(client.get(f"/api/v1/projects/{project_id}/documents").json()) == 2


def test_cannot_compare_documents_from_other_project(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    other_project_id, other_docs = prepare(client, monkeypatch)
    url = f"/api/v1/projects/{project_id}/comparisons"
    failed = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": other_docs["znp"][0],
    }]})
    assert failed.status_code == 422
    assert client.get(url).json() == []
    assert other_project_id != project_id


def test_legacy_comparison_is_visible_with_saved_result(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    analyzed = client.post("/api/v1/requirements/analyze", json={
        "project_id": project_id, "tu_document_id": docs["tu"][0],
        "znp_document_id": docs["znp"][0],
    })
    assert analyzed.status_code == 200, analyzed.text
    url = f"/api/v1/projects/{project_id}/comparisons"
    listed = client.get(url)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    assert listed.json()[0]["run_count"] == 1
    assert client.get(url).json()[0]["id"] == listed.json()[0]["id"]



def test_workspace_persists_deepseek_atomization_trace(client, monkeypatch):
    import json
    from app.core.config import settings

    monkeypatch.setattr(settings, "requirements_semantic_atomization_enabled", True)

    from app.documents.parser import ExtractedBlock

    original = ("2.1. Для КЛ-1 предусмотреть алюминиевый кабель "
                "сечением не менее 120 мм² на напряжение 10 кВ.")

    def blocks(data, suffix):
        if data == b"tu":
            return [ExtractedBlock(
                1, 0, "1.1. Для КЛ-1 предусмотреть алюминиевый кабель 120 мм², 10 кВ."
            )]
        return [ExtractedBlock(2, 0, original)]

    def answer(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        if "clause_text" in payload:
            return {"atoms": [
                {"quote": "алюминиевый кабель",
                 "context_quotes": ["2.1. Для КЛ-1 предусмотреть"]},
                {"quote": "сечением не менее 120 мм²",
                 "context_quotes": ["2.1. Для КЛ-1 предусмотреть"]},
                {"quote": "на напряжение 10 кВ.",
                 "context_quotes": ["2.1. Для КЛ-1 предусмотреть"]},
            ]}
        if "tu_candidates" in payload:
            return {"links": [], "search_more": False}
        if "candidates" in payload:
            return {"conflicts": [], "uncertain_ids": []}
        return {"covered": False, "evidence_ids": [],
                "object_consistent": False, "reasoning": "Нет подтверждения"}

    monkeypatch.setattr("app.documents.router.extract_blocks", blocks)
    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", answer)
    project = client.post("/api/v1/projects", json={"name": "DeepSeek atomization"}).json()
    ids = {}
    for kind in ("tu", "znp"):
        uploaded = client.post(
            f"/api/v1/projects/{project['id']}/documents",
            data={"kind": kind},
            files={"file": (f"{kind}.pdf", BytesIO(kind.encode()), "application/pdf")},
        )
        assert uploaded.status_code == 201, uploaded.text
        ids[kind] = uploaded.json()["id"]
    pairs_url = f"/api/v1/projects/{project['id']}/comparisons"
    created = client.post(pairs_url, json={"pairs": [{
        "tu_document_id": ids["tu"], "znp_document_id": ids["znp"],
    }]})
    assert created.status_code == 201, created.text
    pair = created.json()[0]
    run = client.post(f"{pairs_url}/{pair['id']}/runs")
    assert run.status_code == 201, run.text
    details = run.json()["result"]
    atomization = details["trace_info"]["atomization"]
    assert atomization["mode"] == "deepseek_conservative"
    assert atomization["clauses_total"] == 1
    assert atomization["clauses_split"] == 1
    assert atomization["atoms_total"] == 3
    assert atomization["degraded"] is False
    assert details["trace_info"]["znp_atoms_processed"] == 3
    assert details["checked_requirements"][0]["status"] == "needs_review"
    saved = client.get(f"{pairs_url}/{pair['id']}/runs/{run.json()['run']['id']}")
    assert saved.status_code == 200
    assert saved.json()["result"]["trace_info"]["atomization"] == atomization



def test_source_coverage_preflight_is_read_only_and_uses_real_fragments(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    base = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(base, json={"pairs": [{
        "tu_document_id": docs["tu"][0],
        "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    endpoint = f"{base}/{pair['id']}/source-coverage"
    response = client.get(endpoint)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["available"]
    assert data["complete"]
    assert data["by_role"]["atom_source"] == 1
    assert data["unclassified_count"] == 0
    assert client.get(endpoint).json() == data
    assert client.get(f"{base}/{pair['id']}/runs").json() == []



def test_incomplete_znp_preflight_is_advisory_for_full_run(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch, znp_add_unclassified=True)
    base = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(base, json={"pairs": [{
        "tu_document_id": docs["tu"][0],
        "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    preflight = client.get(f"{base}/{pair['id']}/source-coverage")
    assert preflight.status_code == 200
    assert not preflight.json()["complete"]
    assert preflight.json()["unclassified_count"] >= 2
    result = client.post(f"{base}/{pair['id']}/runs")
    assert result.status_code == 201, result.text
    report = result.json()["result"]
    assert report["trace_info"]["degraded"]
    assert report["stats"]["fulfilled"] == 0


def test_authorized_incomplete_znp_run_marks_source_coverage_degraded(
        client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch, znp_add_unclassified=True)
    base = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(base, json={"pairs": [{
        "tu_document_id": docs["tu"][0],
        "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    result = client.post(
        f"{base}/{pair['id']}/runs?allow_incomplete_sources=true",
    )
    assert result.status_code == 201, result.text
    report = result.json()["result"]
    assert report["trace_info"]["source_coverage"]["unclassified_count"] >= 2
    assert report["trace_info"]["degraded"]
    assert report["stats"]["fulfilled"] == 0

def test_pdf_layout_is_localized_in_full_routes(client, monkeypatch):
    from app.core.db import get_db
    from app.core.models import Document
    from app.main import app

    project_id, docs = prepare(client, monkeypatch)
    base = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(base, json={"pairs": [{"tu_document_id": docs["tu"][0],
                                             "znp_document_id": docs["znp"][0]}]}).json()[0]
    session = app.dependency_overrides[get_db]()
    db = next(session)
    try:
        def forbidden(*args, **kwargs):
            return {"links": [], "atoms": [], "search_more": False,
                    "covered": False, "object_consistent": False, "evidence_ids": [],
                    "conflicts": [], "uncertain_ids": []}

        monkeypatch.setattr("app.requirements.checkpoints.CheckpointedDeepSeek.complete_json", forbidden)
        monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", forbidden)
        for kind, version in (("tu", "text-v3"), ("znp", "tesseract-v3+review1")):
            doc = db.get(Document, docs[kind][0])
            doc.extraction_version = version
            db.commit()
            preflight = client.get(f"{base}/{pair['id']}/source-coverage").json()
            assert not preflight["complete"]
            assert preflight["table_structure_unverified"] == [doc.id]
            for mode in ("true", "false"):
                result = client.post(f"{base}/{pair['id']}/runs?test_mode={mode}&allow_incomplete_sources=true")
                if mode == "true":
                    assert result.status_code == 422
                else:
                    assert result.status_code == 201, result.text
                    assert result.json()["result"]["stats"].get("fulfilled", 0) == 0
            legacy = client.post("/api/v1/requirements/analyze", json={"project_id": project_id, "allow_incomplete_sources": True})
            assert legacy.status_code == 200, legacy.text
            assert legacy.json()["stats"].get("fulfilled", 0) == 0
            doc.extraction_version = "text-v3+flow1"
            db.commit()
        assert len(client.get(f"{base}/{pair['id']}/runs").json()) == 2
    finally:
        session.close()


def test_incomplete_primary_matching_saves_partial_and_preserves_history(client, monkeypatch):
    project_id, docs = prepare(client, monkeypatch)
    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0],
        "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    runs_url = f"{url}/{pair['id']}/runs"
    first = client.post(runs_url)
    assert first.status_code == 201
    assert first.json()["run"]["is_current"] is True
    before = client.get(f"/api/v1/requirements/projects/{project_id}/verifications").json()
    findings = client.get(f"/api/v1/projects/{project_id}/findings").json()
    def invalid_reply(self, **kwargs):
        return {"unexpected": True}
    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", invalid_reply)
    response = client.post(runs_url)
    assert response.status_code == 201, response.text
    data = response.json()
    result = data["result"]
    assert result["trace_info"]["partial_result"]["matching_unreviewed"] == 1
    assert result["trace_info"]["degraded"] is True
    assert result["checked_requirements"][0]["status"] == "needs_review"
    assert result["trace_info"]["znp_atom_results"][0]["model_checked"] is False
    assert len(client.get(runs_url).json()) == 2
    assert data["run"]["assessment_state"] == "incomplete"
    assert data["run"]["is_current"] is False
    pair_state = client.get(url + "/" + pair["id"]).json()
    assert pair_state["current_run_id"] == first.json()["run"]["id"]
    assert pair_state["status"] == "incomplete"
    assert pair_state["latest_attempt"]["id"] == data["run"]["id"]
    assert pair_state["latest_attempt"]["assessment_state"] == "incomplete"
    assert client.get(runs_url + "/" + first.json()["run"]["id"]).json()["result"] == first.json()["result"]
    assert client.get(f"/api/v1/requirements/projects/{project_id}/verifications").json() == before
    assert client.get(f"/api/v1/projects/{project_id}/findings").json() == findings



def test_tu_preflight_audits_actual_extracted_requirements(client, monkeypatch):
    from app.core.db import get_db
    from app.core.models import Fragment
    from app.main import app

    project_id, docs = prepare(client, monkeypatch)
    session = app.dependency_overrides[get_db]()
    db = next(session)
    try:
        # A catalog fragment must not vanish just because the legacy TU
        # extractor skipped it. It is not automatically an obligation.
        db.add(Fragment(document_id=docs["tu"][0], page=1, position=1,
                        text="Перечень сокращений", block_type="heading"))
        db.add(Fragment(document_id=docs["tu"][0], page=1, position=2,
                        text="РЗА — релейная защита и автоматика",
                        block_type="table_row"))
        db.commit()
    finally:
        session.close()
    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    root = f"{url}/{pair['id']}"
    audit = client.get(root + "/source-coverage").json()
    assert not audit["complete"]
    assert audit["tu_source_coverage"]["unclassified_count"] >= 1
    run = client.post(root + "/runs")
    assert run.status_code == 201, run.text
    result = run.json()["result"]
    assert not result["trace_info"]["tu_source_coverage"]["complete"]
    assert result["trace_info"]["degraded"]
    assert result["stats"]["fulfilled"] == 0


def test_short_unnumbered_znp_uses_structural_extraction_before_empty_check(client, monkeypatch):
    from app.core.db import get_db
    from app.core.models import Fragment
    from app.main import app
    from sqlalchemy import select

    project_id, docs = prepare(client, monkeypatch)
    session = app.dependency_overrides[get_db]()
    db = next(session)
    try:
        fragment = db.scalar(select(Fragment).where(Fragment.document_id == docs["znp"][0]))
        fragment.text = "Линия КЛ-1: 10 кВ."
        db.commit()
    finally:
        session.close()
    url = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(url, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    run = client.post(f"{url}/{pair['id']}/runs?allow_incomplete_sources=true")
    assert run.status_code == 201, run.text
    assert run.json()["result"]["trace_info"]["znp_atoms_total"] == 1


def test_source_recovery_uses_budget_and_keeps_raw_metadata_searchable(client, monkeypatch):
    from app.core.config import settings
    project_id, docs = prepare(client, monkeypatch, znp_add_unclassified=True)
    monkeypatch.setattr(settings, "requirements_source_recovery_enabled", True)
    calls = []

    def model(self, *, system_prompt, user_prompt):
        payload = json.loads(user_prompt)
        if payload.get("phase") == "source_recovery":
            calls.append(payload["fragment_id"])
            return {"fragment_id": payload["fragment_id"], "role": "metadata"}
        if "znp_atom" in payload or "znp_candidates" in payload:
            return {"links": [], "search_more": False}
        return {"atoms": []}

    monkeypatch.setattr("app.ai.deepseek.DeepSeekClient.complete_json", model)
    root = f"/api/v1/projects/{project_id}/comparisons"
    pair = client.post(root, json={"pairs": [{
        "tu_document_id": docs["tu"][0], "znp_document_id": docs["znp"][0],
    }]}).json()[0]
    endpoint = f"{root}/{pair['id']}"
    audit = client.get(endpoint + "/source-coverage").json()
    assert audit["source_recovery_max_calls"] >= 2
    assert not calls
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 1)
    refusal = client.post(endpoint + "/runs")
    assert refusal.status_code == 422
    assert not calls
    monkeypatch.setattr(settings, "requirements_llm_max_calls", 250)
    response = client.post(endpoint + "/runs")
    assert response.status_code == 201, response.text
    trace = response.json()["result"]["trace_info"]
    assert len(calls) >= 2
    assert 1 <= trace["llm_usage"]["attempted_by_phase"]["source_recovery"] <= len(calls)
    assert trace["source_recovery"]["secondary_znp"] >= 2
    assert trace["secondary_source_candidates"] >= 2
    assert trace["source_coverage"]["complete"] is False
    assert trace["source_coverage"]["verdict_policy"] == "local_evidence_only"
