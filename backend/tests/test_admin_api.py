"""Admin access, health endpoint and diagnostics configuration tests."""
from pydantic import SecretStr
import pytest

from app.core.config import Settings, settings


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
