"""Admin access, health endpoint and diagnostics configuration tests."""
from fastapi import HTTPException
from pydantic import SecretStr
import pytest
import secrets

from app.admin.access import require_admin
from app.admin.health import build_admin_health
from app.core.config import Settings, settings


@pytest.fixture
def admin_access(monkeypatch):
    def configure(*, enabled=True, token="test-admin-token", git_sha="abc123"):
        monkeypatch.setattr(settings, "admin_enabled", enabled)
        monkeypatch.setattr(settings, "admin_token", SecretStr(token))
        monkeypatch.setattr(settings, "git_sha", git_sha)
    return configure


def test_admin_defaults_are_disabled(monkeypatch):
    for key in ("ADMIN_ENABLED", "ADMIN_TOKEN", "GIT_SHA"):
        monkeypatch.delenv(key, raising=False)
    clean = Settings(_env_file=None)
    assert clean.admin_enabled is False
    assert clean.admin_token.get_secret_value() == ""
    assert clean.git_sha == "unknown"


def test_admin_settings_read_from_environment(monkeypatch):
    monkeypatch.setenv("ADMIN_ENABLED", "true")
    monkeypatch.setenv("ADMIN_TOKEN", "secret-token")
    monkeypatch.setenv("GIT_SHA", "abc123")
    loaded = Settings(_env_file=None)
    assert loaded.admin_enabled is True
    assert loaded.admin_token.get_secret_value() == "secret-token"
    assert loaded.git_sha == "abc123"
    assert "secret-token" not in repr(loaded.admin_token)


def test_require_admin_hides_when_disabled(admin_access):
    admin_access(enabled=False)
    with pytest.raises(HTTPException) as exc:
        require_admin(None)
    assert exc.value.status_code == 404


def test_require_admin_hides_when_token_is_empty(admin_access):
    admin_access(enabled=True, token="")
    with pytest.raises(HTTPException) as exc:
        require_admin(None)
    assert exc.value.status_code == 404


def test_require_admin_rejects_missing_header(admin_access):
    admin_access()
    with pytest.raises(HTTPException) as exc:
        require_admin(None)
    assert exc.value.status_code == 401


def test_require_admin_rejects_wrong_token(admin_access):
    admin_access()
    with pytest.raises(HTTPException) as exc:
        require_admin("wrong-token")
    assert exc.value.status_code == 401


def test_require_admin_accepts_correct_token(admin_access):
    admin_access()
    assert require_admin("test-admin-token") is None


def test_require_admin_uses_constant_time_compare(admin_access, monkeypatch):
    admin_access()
    calls = []
    real = secrets.compare_digest
    monkeypatch.setattr(
        "app.admin.access.secrets.compare_digest",
        lambda left, right: calls.append((left, right)) or real(left, right),
    )
    require_admin("test-admin-token")
    assert calls == [(b"test-admin-token", b"test-admin-token")]


def test_admin_health_requires_token(client, admin_access):
    admin_access()
    assert client.get("/api/v1/admin/health").status_code == 401
    assert client.get("/api/v1/admin/health", headers={"X-Admin-Token": "wrong"}).status_code == 401
    response = client.get("/api/v1/admin/health", headers={"X-Admin-Token": "test-admin-token"})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_admin_health_hidden_when_disabled(client, admin_access):
    admin_access(enabled=False)
    assert client.get("/api/v1/admin/health").status_code == 404
    assert client.get(
        "/api/v1/admin/health", headers={"X-Admin-Token": "test-admin-token"},
    ).status_code == 404


def test_existing_health_and_projects_remain_available(client, admin_access):
    admin_access(enabled=False)
    assert client.get("/health").json() == {"status": "ok"}
    projects = client.get("/api/v1/projects")
    assert projects.status_code == 200
    assert isinstance(projects.json(), list)


def test_build_admin_health_reports_backend_status(admin_access, monkeypatch):
    admin_access(git_sha="abc123")
    monkeypatch.delenv("VCS_REF", raising=False)
    result = build_admin_health(None)
    assert result["backend"] == {"status": "ok", "git_sha": "abc123"}


def test_build_admin_health_prefers_vcs_ref_environment(admin_access, monkeypatch):
    admin_access(git_sha="abc123")
    monkeypatch.setenv("VCS_REF", "deadbeef")
    assert build_admin_health(None)["backend"]["git_sha"] == "deadbeef"


def test_build_admin_health_does_not_expose_secrets(admin_access, monkeypatch):
    admin_access(token="very-secret-admin-token")
    monkeypatch.delenv("VCS_REF", raising=False)
    result = build_admin_health(None)
    text = repr(result)
    assert "very-secret-admin-token" not in text
    assert "database_url" not in text
    assert "deepseek_api_key" not in text
