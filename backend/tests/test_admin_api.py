"""Admin access, health endpoint and diagnostics configuration tests."""
from fastapi import HTTPException
from pydantic import SecretStr
import pytest
import secrets
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.admin.access import require_admin
from app.admin.health import build_admin_health
from app.core.config import Settings, settings
from app.core.db import Base
from app.core.models import OperationJob


@pytest.fixture
def make_health_db():
    engines = []
    def create(*, with_migrations=True, with_operations=True):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(engine)
        if not with_operations:
            with engine.begin() as connection:
                connection.execute(text("DROP TABLE operation_jobs"))
        if with_migrations:
            with engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"
                ))
                connection.execute(text(
                    "INSERT INTO alembic_version (version_num) VALUES ('0015')"
                ))
        engines.append(engine)
        return sessionmaker(bind=engine)()
    yield create
    for engine in engines:
        engine.dispose()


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
    assert "status" in response.json()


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


def test_build_admin_health_reports_backend_status(admin_access, make_health_db, monkeypatch):
    admin_access(git_sha="abc123")
    monkeypatch.delenv("VCS_REF", raising=False)
    result = build_admin_health(make_health_db())
    assert result["backend"] == {"status": "ok", "git_sha": "abc123"}


def test_build_admin_health_prefers_vcs_ref_environment(admin_access, make_health_db, monkeypatch):
    admin_access(git_sha="abc123")
    monkeypatch.setenv("VCS_REF", "deadbeef")
    assert build_admin_health(make_health_db())["backend"]["git_sha"] == "deadbeef"


def test_build_admin_health_does_not_expose_secrets(admin_access, make_health_db, monkeypatch):
    admin_access(token="very-secret-admin-token")
    monkeypatch.delenv("VCS_REF", raising=False)
    result = build_admin_health(make_health_db())
    payload = repr(result)
    assert "very-secret-admin-token" not in payload
    assert "database_url" not in payload
    assert "deepseek_api_key" not in payload


def test_build_admin_health_reports_database_migration(admin_access, make_health_db):
    admin_access()
    result = build_admin_health(make_health_db())
    assert result["database"] == {"status": "ok", "migration": "0015"}
    assert result["status"] == "ok"


def test_build_admin_health_marks_degraded_without_migration_table(admin_access, make_health_db):
    admin_access()
    db = make_health_db(with_migrations=False)
    result = build_admin_health(db)
    assert result["database"] == {"status": "error", "migration": None}
    assert result["status"] == "degraded"


def test_build_admin_health_counts_operations(admin_access, make_health_db):
    admin_access()
    db = make_health_db()
    for status in ("queued", "running", "paused", "failed", "completed", "cancelled"):
        db.add(OperationJob(project_id="p1", kind="comparison", status=status, params={}))
    db.commit()
    assert build_admin_health(db)["operations"] == {"active": 3, "failed": 1}


def test_build_admin_health_reports_zero_operations_when_empty(admin_access, make_health_db):
    admin_access()
    assert build_admin_health(make_health_db())["operations"] == {"active": 0, "failed": 0}


def test_admin_health_endpoint_returns_complete_payload(client, admin_access):
    admin_access(token="very-secret-admin-token")
    response = client.get(
        "/api/v1/admin/health", headers={"X-Admin-Token": "very-secret-admin-token"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"status", "backend", "database", "operations"}
    assert set(payload["backend"]) == {"status", "git_sha"}
    assert set(payload["database"]) == {"status", "migration"}
    assert set(payload["operations"]) == {"active", "failed"}
    serialized = str(payload)
    assert "very-secret-admin-token" not in serialized
    assert "database_url" not in serialized
    assert "deepseek_api_key" not in serialized


def test_admin_health_composes_healthy_status(admin_access, make_health_db):
    admin_access(git_sha="abc123")
    from app.admin.router import health
    result = health(make_health_db())
    assert result["status"] == "ok"
    assert result["backend"] == {"status": "ok", "git_sha": "abc123"}
    assert result["database"] == {"status": "ok", "migration": "0015"}
    assert result["operations"] == {"active": 0, "failed": 0}


def test_admin_health_degrades_when_operations_query_fails(admin_access, make_health_db):
    admin_access()
    from app.admin.router import health
    result = health(make_health_db(with_operations=False))
    assert result["database"]["status"] == "ok"
    assert result["operations"] == {"active": None, "failed": None}
    assert result["status"] == "degraded"
