"""Operations must persist in the DB and outlive the request that starts them."""
from io import BytesIO
from threading import Event, Lock
from types import SimpleNamespace
import time

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import pytest

from app.core.db import Base, get_db
from app.main import app
from app.documents.parser import ExtractedBlock


@pytest.fixture
def ops_client(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'jobs.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("app.operations.SessionLocal", Session)
    from app.core.config import settings
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")

    def override():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = override
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def wait_for(client, url, wanted="completed"):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        job = response.json()
        if job["status"] in ("completed", "failed", "cancelled"):
            assert job["status"] == wanted, job
            return job
        time.sleep(.035)
    pytest.fail("Background job did not finish")


def create_project(client):
    response = client.post("/api/v1/projects", json={"name": "Проверка восстановления"})
    assert response.status_code == 201
    return response.json()["id"]


def test_budget_pause_requires_higher_limit_and_keeps_job_resumable(ops_client, monkeypatch):
    from app.core.models import OperationJob, ComparisonLLMCheckpoint
    from app import operations

    project_id = create_project(ops_client)
    with operations.SessionLocal() as db:
        job = OperationJob(
            project_id=project_id, kind="comparison", status="paused",
            stage="budget_paused", params={"pair_ids": [], "llm_token_budget": 1000},
            message="budget paused",
        )
        db.add(job)
        db.flush()
        db.add(ComparisonLLMCheckpoint(
            job_id=job.id, fingerprint="d" * 64, phase="matching", status="sent",
            attempts=1, tokens_reserved=100, tokens_in_flight=100,
            reserved_attempts=1,
        ))
        db.commit()
        job_id = job.id
    submitted = []
    monkeypatch.setattr(operations._workers, "submit", lambda callback, ident: submitted.append(ident))
    url = f"/api/v1/projects/{project_id}/operations/{job_id}/resume"
    assert ops_client.post(url, json={}).status_code == 422
    assert ops_client.post(url, json={"llm_token_budget": 1000}).status_code == 422
    assert ops_client.post(url, json={"llm_token_budget": 2000}).status_code == 409
    response = ops_client.post(url, json={
        "llm_token_budget": 2000, "accept_replay_risk": True,
    })
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "queued"
    assert response.json()["checkpoint"]["token_budget"] == 2000
    assert response.json()["checkpoint"]["tokens_reserved"] == 0
    assert response.json()["checkpoint"]["tokens_uncertain"] == 100
    assert submitted == [job_id]


def test_budget_pause_is_not_failed_or_completed(ops_client, monkeypatch):
    from app.core.models import OperationJob
    from app.requirements.checkpoints import ComparisonTokenBudget
    from app import operations

    project_id = create_project(ops_client)
    with operations.SessionLocal() as db:
        job = OperationJob(
            project_id=project_id, kind="comparison", status="queued",
            stage="queued", params={"pair_ids": [], "llm_token_budget": 1000},
            message="queued",
        )
        db.add(job)
        db.commit()
        job_id = job.id
    def stop_for_budget(*args):
        raise ComparisonTokenBudget("Budget reached")
    monkeypatch.setattr(operations, "_run_comparisons", stop_for_budget)
    operations._worker(job_id)
    with operations.SessionLocal() as db:
        job = db.get(OperationJob, job_id)
        assert job.status == "paused"
        assert job.stage == "budget_paused"
        assert job.result is None
        assert job.completed_at is None


def create_document(client, project_id, kind, monkeypatch):
    monkeypatch.setattr(
        "app.documents.router.extract_blocks",
        lambda data, suffix: [ExtractedBlock(1, 0, "1.1. Установить мощность 150 кВт")],
    )
    response = client.post(
        f"/api/v1/projects/{project_id}/documents",
        data={"kind": kind},
        files={"file": (f"{kind}.pdf", BytesIO(b"valid pdf mock"), "application/pdf")},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_upload_survives_client_refresh_and_reports_true_stages(ops_client, monkeypatch):
    project_id = create_project(ops_client)

    def slow_ocr(data, suffix):
        time.sleep(.15)
        return [ExtractedBlock(1, 0, "1.1. Установить максимальную мощность 150 кВт")]

    monkeypatch.setattr("app.operations.extract_blocks", slow_ocr)
    response = ops_client.post(
        f"/api/v1/projects/{project_id}/operations/upload",
        data={"kind": "tu"},
        files={"file": ("tu.pdf", BytesIO(b"pdf data"), "application/pdf")},
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] in ("queued", "running")
    assert job["kind"] == "upload"

    # A new browser request recovers the same operation id, not a fresh job.
    with TestClient(app) as after_reload:
        listed = after_reload.get(f"/api/v1/projects/{project_id}/operations")
        assert listed.status_code == 200
        assert listed.json()[0]["id"] == job["id"]
        finished = wait_for(
            after_reload,
            f"/api/v1/projects/{project_id}/operations/{job['id']}",
        )
    assert finished["result"]["document_id"]
    assert finished["completed_at"] is not None
    assert len(ops_client.get(f"/api/v1/projects/{project_id}/documents").json()) == 1


def test_failed_upload_stays_failed_after_refresh(ops_client, monkeypatch):
    project_id = create_project(ops_client)

    def broken(data, suffix):
        raise ValueError("test parser exception")

    monkeypatch.setattr("app.operations.extract_blocks", broken)
    response = ops_client.post(
        f"/api/v1/projects/{project_id}/operations/upload",
        data={"kind": "znp"},
        files={"file": ("bad.pdf", BytesIO(b"bad file"), "application/pdf")},
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    job = wait_for(ops_client,
                   f"/api/v1/projects/{project_id}/operations/{job_id}",
                   wanted="failed")
    assert "test parser exception" in job["error"]
    assert job["progress_current"] is None
    assert not ops_client.get(f"/api/v1/projects/{project_id}/documents").json()
    assert ops_client.get(f"/api/v1/projects/{project_id}/operations").json()[0]["status"] == "failed"


def test_batch_comparisons_complete_after_request_returns(ops_client, monkeypatch):
    project_id = create_project(ops_client)
    tu = create_document(ops_client, project_id, "tu", monkeypatch)
    znp = create_document(ops_client, project_id, "znp", monkeypatch)
    second_znp = create_document(ops_client, project_id, "znp", monkeypatch)
    create = ops_client.post(
        f"/api/v1/projects/{project_id}/comparisons", json={"pairs": [
            {"tu_document_id": tu, "znp_document_id": znp},
            {"tu_document_id": tu, "znp_document_id": second_znp},
        ]},
    )
    assert create.status_code == 201, create.text
    pair_ids = [p["id"] for p in create.json()]

    def mock_run(pid, pair_id, db, progress_callback=None, **kwargs):
        time.sleep(.09)
        return {"run": {"id": "saved-" + pair_id}}

    monkeypatch.setattr("app.operations.execute_comparison", mock_run)
    start = ops_client.post(
        f"/api/v1/projects/{project_id}/operations",
        json={"kind": "comparison_batch", "pair_ids": pair_ids},
    )
    assert start.status_code == 202, start.text
    job_id = start.json()["id"]
    assert start.json()["progress_current"] is None

    duplicate = ops_client.post(
        f"/api/v1/projects/{project_id}/operations",
        json={"kind": "comparison", "pair_ids": pair_ids[:1]},
    )
    assert duplicate.status_code == 409
    finished = wait_for(ops_client, f"/api/v1/projects/{project_id}/operations/{job_id}")
    assert finished["progress_current"] == finished["progress_total"] == 2
    assert [item["pair_id"] for item in finished["result"]["runs"]] == pair_ids
    assert len(ops_client.get(f"/api/v1/projects/{project_id}/operations").json()) == 1


def test_operation_rejects_foreign_project_documents(ops_client, monkeypatch):
    first = create_project(ops_client)
    second = create_project(ops_client)
    document = create_document(ops_client, first, "tu", monkeypatch)
    response = ops_client.post(
        f"/api/v1/projects/{second}/operations",
        json={"kind": "normative_extract", "document_id": document},
    )
    assert response.status_code == 422
    assert ops_client.get(f"/api/v1/projects/{second}/operations").json() == []


def mock_normative_batch(doc, offset, total=3):
    record = SimpleNamespace(model_dump=lambda mode=None: {
        "code": f"TEST-{offset}", "reference_kind": "normative",
        "status": "unknown", "registry_status": None, "replacement": None,
        "source_url": None, "checked_at": None, "pages": [],
        "reason": "unavailable", "source": "unknown",
    })
    return SimpleNamespace(
        document_id=doc.id, total=1, active=0, obsolete=0, unknown=1,
        findings_created=0, findings_already_existing=0, checked=[record],
        document_total=total, offset=offset,
        next_offset=offset + 1 if offset + 1 < total else None,
    )


def test_normative_check_stores_batch_progress_and_final_report(ops_client, monkeypatch):
    project_id = create_project(ops_client)
    doc_id = create_document(ops_client, project_id, "tu", monkeypatch)

    def fake_check(db, document, offset, limit, refresh):
        time.sleep(.055)
        return mock_normative_batch(document, offset)

    monkeypatch.setattr("app.operations.check_document_standards", fake_check)
    response = ops_client.post(
        f"/api/v1/projects/{project_id}/operations",
        json={"kind": "normative_check", "document_id": doc_id},
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    completed = wait_for(
        ops_client, f"/api/v1/projects/{project_id}/operations/{job_id}",
    )
    assert completed["progress_total"] == 3
    assert completed["progress_current"] == 3
    assert completed["result"]["total"] == 3
    assert len(completed["result"]["checked"]) == 3


def test_normative_check_can_stop_after_current_batch(ops_client, monkeypatch):
    project_id = create_project(ops_client)
    doc_id = create_document(ops_client, project_id, "tu", monkeypatch)
    started = Event()

    def fake_check(db, document, offset, limit, refresh):
        started.set()
        time.sleep(.2)
        return mock_normative_batch(document, offset)

    monkeypatch.setattr("app.operations.check_document_standards", fake_check)
    response = ops_client.post(
        f"/api/v1/projects/{project_id}/operations",
        json={"kind": "normative_check", "document_id": doc_id},
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    assert started.wait(4)
    stopped = ops_client.post(
        f"/api/v1/projects/{project_id}/operations/{job_id}/cancel",
    )
    assert stopped.status_code == 200
    job = wait_for(
        ops_client, f"/api/v1/projects/{project_id}/operations/{job_id}",
        wanted="cancelled",
    )
    assert job["progress_current"] == 1
    assert job["progress_total"] == 3
    assert job["result"]["total"] == 1


def test_background_worker_queue_does_not_exhaust_db_pool(ops_client, monkeypatch):
    """The third CPU/network-heavy operation waits without acquiring a DB connection."""
    jobs = []
    started = []
    lock = Lock()
    two_started = Event()
    release = Event()

    def slow_check(db, document, offset, limit, refresh):
        with lock:
            started.append(document.id)
            if len(started) == 2:
                two_started.set()
        if not release.wait(5):
            raise AssertionError("Test worker was never released")
        return mock_normative_batch(document, offset, total=1)

    monkeypatch.setattr("app.operations.check_document_standards", slow_check)
    try:
        for _ in range(3):
            project_id = create_project(ops_client)
            document_id = create_document(ops_client, project_id, "tu", monkeypatch)
            response = ops_client.post(
                f"/api/v1/projects/{project_id}/operations",
                json={"kind": "normative_check", "document_id": document_id},
            )
            assert response.status_code == 202, response.text
            jobs.append((project_id, response.json()["id"]))

        assert two_started.wait(4), "Two worker slots were not started"
        third_project, third_id = jobs[2]
        third_status = ops_client.get(
            f"/api/v1/projects/{third_project}/operations/{third_id}"
        )
        assert third_status.status_code == 200, third_status.text
        assert third_status.json()["status"] == "queued"
        assert len(started) == 2
    finally:
        release.set()

    for project_id, job_id in jobs:
        finished = wait_for(
            ops_client, f"/api/v1/projects/{project_id}/operations/{job_id}"
        )
        assert finished["status"] == "completed"


def test_comparison_details_are_persisted_while_running(ops_client, monkeypatch):
    """A new browser request sees the current TU clause and stage, not a fake timer."""
    project_id = create_project(ops_client)
    tu = create_document(ops_client, project_id, "tu", monkeypatch)
    znp = create_document(ops_client, project_id, "znp", monkeypatch)
    response = ops_client.post(
        f"/api/v1/projects/{project_id}/comparisons",
        json={"pairs": [{"tu_document_id": tu, "znp_document_id": znp}]},
    )
    assert response.status_code == 201
    pair_id = response.json()[0]["id"]
    started = Event()
    release = Event()

    def fake_run(pid, comparison_id, db, progress_callback=None, **kwargs):
        assert progress_callback is not None
        for stage in ("reading", "preparing", "embedding"):
            progress_callback(stage, 0, 4, None)
        progress_callback("verifying", 2, 4, "4.3")
        started.set()
        if not release.wait(5):
            raise AssertionError("The comparison worker was not released")
        progress_callback("verifying", 3, 4, None)
        progress_callback("verifying", 4, 4, None)
        progress_callback("persisting", 4, 4, None)
        progress_callback("snapshot", 4, 4, None)
        return {"run": {"id": "saved-run"}}

    monkeypatch.setattr("app.operations.execute_comparison", fake_run)
    job = ops_client.post(
        f"/api/v1/projects/{project_id}/operations",
        json={"kind": "comparison", "pair_ids": [pair_id]},
    )
    assert job.status_code == 202, job.text
    job_id = job.json()["id"]

    try:
        assert started.wait(4)
        # Simulates refreshing the browser: a separate GET reads persisted progress.
        snapshot = ops_client.get(f"/api/v1/projects/{project_id}/operations/{job_id}")
        assert snapshot.status_code == 200, snapshot.text
        state = snapshot.json()
        assert state["status"] == "running"
        assert state["stage"] == "verifying"
        detail = state["result"]["comparison_progress"]
        assert detail["pair_id"] == pair_id
        assert detail["pair_index"] == detail["pair_total"] == 1
        assert detail["requirements_current"] == 2
        assert detail["requirements_total"] == 4
        assert detail["current_clause"] == "4.3"
        assert detail["remaining_seconds"] is None
        assert ops_client.get(
            f"/api/v1/projects/{project_id}/operations"
        ).json()[0]["result"]["comparison_progress"] == detail
    finally:
        release.set()

    completed = wait_for(
        ops_client, f"/api/v1/projects/{project_id}/operations/{job_id}"
    )
    assert completed["result"]["runs"] == [{"pair_id": pair_id, "run_id": "saved-run"}]
    assert completed["result"]["comparison_progress"]["stage"] == "snapshot"


@pytest.mark.parametrize("allow_incomplete", [False, True])
def test_comparison_can_pause_and_resume_same_operation(ops_client, monkeypatch, allow_incomplete):
    from app.core.config import settings
    monkeypatch.setattr(settings, "__pydantic_fields_set__", set(settings.model_fields_set) - {"requirements_grouped_matching_enabled"})
    monkeypatch.setattr(settings, "requirements_stage_batching_enabled", True)
    project = create_project(ops_client)
    tu = create_document(ops_client, project, "tu", monkeypatch)
    znp = create_document(ops_client, project, "znp", monkeypatch)
    pair = ops_client.post(
        f"/api/v1/projects/{project}/comparisons",
        json={"pairs": [{"tu_document_id": tu, "znp_document_id": znp}]},
    ).json()[0]["id"]
    started = Event()
    continue_run = Event()
    attempts = []
    permissions = []
    formats = []

    def worker(pid, comparison_id, db, progress_callback=None, **kwargs):
        attempts.append(kwargs.get("checkpoint_job_id"))
        permissions.append(kwargs.get("allow_incomplete_sources"))
        formats.append(tuple(kwargs.get(key) for key in ("grouped_matching", "stage_batching", "promote_points", "compact_format", "review_conditions", "conflict_first")))
        progress_callback("verifying", 1, 2, "1.1")
        if len(attempts) == 1:
            started.set()
            assert continue_run.wait(5)
        progress_callback("verifying", 2, 2, "1.2")
        return {"run": {"id": "resumed-result"}}

    monkeypatch.setattr("app.operations.execute_comparison", worker)
    created = ops_client.post(f"/api/v1/projects/{project}/operations", json={
        "kind": "comparison", "pair_ids": [pair],
        "allow_incomplete_sources": allow_incomplete,
    })
    assert created.status_code == 202
    job_id = created.json()["id"]
    assert started.wait(4)
    pause = ops_client.post(
        f"/api/v1/projects/{project}/operations/{job_id}/pause",
    )
    assert pause.status_code == 200
    assert pause.json()["pause_requested"] is True
    continue_run.set()

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        paused = ops_client.get(
            f"/api/v1/projects/{project}/operations/{job_id}",
        ).json()
        if paused["status"] == "paused":
            break
        time.sleep(.02)
    assert paused["status"] == "paused", paused
    assert paused["result"]["comparison_progress"]["requirements_current"] == 1

    # Changing the deployment config must not change this saved job format.
    monkeypatch.setattr(settings, "requirements_grouped_matching_enabled", False)
    resumed = ops_client.post(
        f"/api/v1/projects/{project}/operations/{job_id}/resume",
        json={"accept_replay_risk": False},
    )
    assert resumed.status_code == 200
    finished = wait_for(
        ops_client, f"/api/v1/projects/{project}/operations/{job_id}",
    )
    assert finished["status"] == "completed"
    assert finished["result"]["runs"] == [{"pair_id": pair, "run_id": "resumed-result"}]
    assert attempts == [job_id, job_id]
    assert permissions == [allow_incomplete, allow_incomplete]
    assert formats[0] == formats[1]
    assert formats[0] == (True, True, True, True, False, True)
