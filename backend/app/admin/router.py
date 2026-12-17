"""Protected admin API endpoints."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.admin.access import require_admin
from app.admin.health import build_admin_health
from app.core.db import get_db

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/health")
def health(db: Session = Depends(get_db)):
    return build_admin_health(db)
