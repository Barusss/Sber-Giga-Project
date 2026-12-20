from uuid import uuid4
from contextlib import closing
from app.main import app
from app.core.db import get_db

from pydantic import SecretStr
from app.core.config import settings
from app.benchmarks.targeted import run_targeted
from app.benchmark_execution.storage import save_run


def test_benchmark_routes_require_admin_and_compare(client, monkeypatch):
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr(settings, "admin_token", SecretStr("bench-secret"))
    url = "/api/v1/admin/benchmarks"
    headers = {"X-Admin-Token": "bench-secret"}
    assert client.get(url).status_code == 401
    assert client.get(url, headers=headers).json()["items"] == []
    a = run_targeted(split="development")
    a.update(run_id=str(uuid4()), git_sha="a"*40)
    with closing(app.dependency_overrides[get_db]()) as sessions:
        save_run(next(sessions), a)
    b = {**a, "run_id": str(uuid4()), "git_sha": "b"*40}
    with closing(app.dependency_overrides[get_db]()) as sessions:
        save_run(next(sessions), b)
    listed = client.get(url, headers=headers).json()
    assert len(listed["items"]) == 2
    assert "cases" not in listed["items"][0]
    detail = client.get(url+"/"+a["run_id"], headers=headers).json()
    assert len(detail["cases"]) == 8
    comparison = client.get(url+"/compare", headers=headers,
                            params={"baseline": a["run_id"], "candidate": b["run_id"]}).json()
    assert comparison["compatible"]
    assert comparison["delta"]["task_success_pp"] == 0
    assert client.get(url+"/missing", headers=headers).status_code == 404
    assert client.post(url, headers=headers, json=a).status_code == 405
    monkeypatch.setattr(settings, "admin_enabled", False)
    assert client.get(url, headers=headers).status_code == 404


def test_expanded_report_storage_and_version_isolation(client, monkeypatch):
    from app.benchmarks.targeted import EXPANDED_DATASET

    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr(settings, "admin_token", SecretStr("bench-secret"))
    headers = {"X-Admin-Token": "bench-secret"}
    url = "/api/v1/admin/benchmarks"
    old = run_targeted(split="development")
    new = run_targeted(split="development", dataset_path=EXPANDED_DATASET)
    for report in (old, new):
        report.update(run_id=str(uuid4()), git_sha="a"*40)
        with closing(app.dependency_overrides[get_db]()) as sessions:
            save_run(next(sessions), report)
    detail = client.get(url+"/"+new["run_id"], headers=headers).json()
    assert len(detail["cases"]) == 40
    assert detail["schema_version"] == 4
    comparison = client.get(url+"/compare", headers=headers,
                            params={"baseline": old["run_id"], "candidate": new["run_id"]}).json()
    assert not comparison["compatible"]
