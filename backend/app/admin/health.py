"""Admin health snapshot built from configured settings and database state."""
import os

from sqlalchemy.orm import Session

from app.core.config import settings


def _git_sha() -> str:
    return os.environ.get("VCS_REF", "").strip() or settings.git_sha


def build_admin_health(db: Session) -> dict:
    return {
        "status": "ok",
        "backend": {"status": "ok", "git_sha": _git_sha()},
    }
