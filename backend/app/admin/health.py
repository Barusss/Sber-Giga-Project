"""Admin health snapshot built from configured settings and database state."""
import os

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.models import OperationJob


def _git_sha() -> str:
    return os.environ.get("VCS_REF", "").strip() or settings.git_sha


def _database_health(db: Session) -> dict:
    try:
        migration = db.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
        return {"status": "ok", "migration": migration}
    except SQLAlchemyError:
        db.rollback()
        return {"status": "error", "migration": None}


def _operations_health(db: Session) -> dict:
    try:
        active = db.scalar(
            select(func.count(OperationJob.id)).where(
                OperationJob.status.in_(("queued", "running", "paused"))
            )
        ) or 0
        failed = db.scalar(
            select(func.count(OperationJob.id)).where(OperationJob.status == "failed")
        ) or 0
        return {"active": int(active), "failed": int(failed)}
    except SQLAlchemyError:
        db.rollback()
        return {"active": None, "failed": None}


def build_admin_health(db: Session) -> dict:
    database = _database_health(db)
    operations = _operations_health(db)
    healthy = (
        database["status"] == "ok"
        and operations["active"] is not None
        and operations["failed"] is not None
    )
    return {
        "status": "ok" if healthy else "degraded",
        "backend": {"status": "ok", "git_sha": _git_sha()},
        "database": database,
        "operations": operations,
    }
