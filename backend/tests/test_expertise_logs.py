"""Offline API and persistence checks for the local expertise journal."""
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import httpx
import pytest

from app.ai import diagnostics
from app.ai.deepseek import DeepSeekClient
from app.core.config import Settings, settings
from app.normatives.registry import RosstandartClient


def project(client, name="Журнал"):
    response = client.post("/api/v1/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


def test_private_deepseek_call_is_readable_without_api_key(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "expertise_log_dir", tmp_path)
    monkeypatch.setattr(settings, "expertise_log_capture_payloads", True)
    project_id = project(client)
    other_project = project(client, "Другой проект")
    key = "test-key-not-for-logs"
    request_count = 0

    def fake_http(request):
        nonlocal request_count
        request_count += 1
        assert request.headers["Authorization"] == f"Bearer {key}"
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"links":[]}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 21, "completion_tokens": 4, "total_tokens": 25},
        })

    config = Settings(_env_file=None, deepseek_api_key=key)
    with httpx.Client(transport=httpx.MockTransport(fake_http)) as http:
        ai = DeepSeekClient(config=config, http_client=http)
        with diagnostics.operation_trace(project_id, "comparison", job_id="job-1") as run:
            with diagnostics.operation_trace(project_id, "nested") as nested:
                assert nested == run
                with diagnostics.phase_scope("matching"):
                    assert ai.complete_json(system_prompt="system", user_prompt="PRIVATE TEXT") == {"links": []}
            diagnostics.record("operation.progress", status="completed", stage="complete")

    root = f"/api/v1/expertise-logs/{project_id}"
    assert request_count == 1
    listing = client.get(root).json()
    assert listing["enabled"] and listing["payloads_enabled"]
    assert listing["items"][0]["job_id"] == "job-1"
    assert listing["items"][0]["run_id"] == run
    assert listing["items"][0]["operation_kind"] == "comparison"
    calls = client.get(f"{root}/{run}/calls?service=DeepSeek&status=success").json()["items"]
    assert len(calls) == 1
    call = calls[0]
    assert call["phase"] == "matching"
    assert call["status"] == "success"
    assert call["total_tokens"] == 25
    response = client.get(f"{root}/{run}/calls/{call['call_id']}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    detail = response.json()
    assert detail["request"]["data"]["messages"][1]["content"] == "PRIVATE TEXT"
    assert detail["response"]["data"]["usage"]["total_tokens"] == 25
    assert key not in response.text
    events = client.get(f"{root}/{run}/events?limit=2").json()
    assert len(events["items"]) == 2 and events["next_offset"] == 2
    assert "PRIVATE TEXT" not in (tmp_path / project_id / run / "events.jsonl").read_text(encoding="utf-8")
    assert client.get(f"/api/v1/expertise-logs/{other_project}/{run}/calls").status_code == 404
    assert client.get(f"{root}/{run}/calls/invalid_name").status_code == 404
    assert client.get(f"{root}/{run}/calls?service=Росстандарт").json()["items"] == []

    # Disabling body access must also hide earlier private files.
    monkeypatch.setattr(settings, "expertise_log_capture_payloads", False)
    assert client.get(f"{root}/{run}/calls/{call['call_id']}").json()["request"]["reason"] == "disabled"


def test_metadata_only_and_parallel_events(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "expertise_log_dir", tmp_path)
    monkeypatch.setattr(settings, "expertise_log_capture_payloads", False)
    project_id = project(client)
    with diagnostics.operation_trace(project_id, "upload") as run:
        diagnostics.capture("operation", "request", {"text": "PRIVATE"})
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(copy_context().run, diagnostics.record,
                                   "test.parallel", index=i) for i in range(50)]
            for future in futures:
                future.result()
    path = tmp_path / project_id / run
    assert not (path / "private").exists()
    events = [json.loads(line) for line in (path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sorted(e["index"] for e in events if e["event"] == "test.parallel") == list(range(50))
    assert events[0]["event"] == "run.start" and events[-1]["event"] == "run.finish"


def test_registry_trace_does_not_change_http_behavior(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "expertise_log_dir", tmp_path)
    monkeypatch.setattr(settings, "expertise_log_capture_payloads", True)
    requests = []

    def fake_http(request):
        requests.append(request)
        return httpx.Response(429, text="rate limited", headers={"Retry-After": "60"})

    with httpx.Client(transport=httpx.MockTransport(fake_http)) as http:
        registry = RosstandartClient(http_client=http)
        with diagnostics.operation_trace("registry", "registry_check_code") as run:
            first = registry.lookup("ГОСТ 1234-2020")
            second = registry.lookup("ГОСТ 1234-2020")
    assert first.reason == second.reason == "registry_rate_limited"
    assert len(requests) == 1
    root = f"/api/v1/expertise-logs/registry/{run}"
    calls = client.get(root+"/calls").json()["items"]
    assert len(calls) == 1
    assert calls[0]["service"] == "Росстандарт"
    assert calls[0]["status_code"] == 429
    assert calls[0]["status"] == "error"
    detail = client.get(root+"/calls/"+calls[0]["call_id"]).json()
    assert detail["request"]["data"]["method"] == "GET"
    assert detail["response"]["data"]["body"] == "rate limited"
    assert any(e["event"] == "registry.cooldown" for e in client.get(root+"/events").json()["items"])


def test_log_api_does_not_follow_symlink(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "expertise_log_dir", tmp_path / "logs")
    monkeypatch.setattr(settings, "expertise_log_capture_payloads", True)
    project_id = project(client)
    with diagnostics.operation_trace(project_id, "comparison") as run:
        pass
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "operation-request.json").write_text('{"secret":"not a log"}', encoding="utf-8")
    path = tmp_path / "logs" / project_id / run
    try:
        (path / "private").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    result = client.get(f"/api/v1/expertise-logs/{project_id}/{run}/calls/operation")
    assert result.status_code == 404
    assert "not a log" not in result.text
