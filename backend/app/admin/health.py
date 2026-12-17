"""Admin health snapshot built from configured settings and database state."""
import os

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings


def _git_sha() -> str:
    return os.environ.get("VCS_REF", "").strip() or settings.git_sha


def _database_health(db: Session) -> dict:
    try:
        migration = db.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
        return {"status": "ok", "migration": migration}
    except SQLAlchemyError:
        db.rollback()
        return {"status": "error", "migration": None}


def build_admin_health(db: Session) -> dict:
    database = _database_health(db)
    status = "ok" if database["status"] == "ok" else "degraded"
    return {
        "status": status,
        "backend": {"status": "ok", "git_sha": _git_sha()},
        "database": database,
    }
