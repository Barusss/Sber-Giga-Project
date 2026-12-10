from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, or_, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.ai import diagnostics
from app.core.models import Normative, Document, Project, ReviewState, NormativeVerification, Finding
from app.normatives.extraction import (
    ExtractionResult, extract_normative_facts, is_ignored_reference, normalize_code,
)
from app.normatives.verification import (
    DEFAULT_STANDARDS_BATCH, MAX_STANDARDS_BATCH, VerificationReport, check_document_standards,
    refresh_registry_code, DocumentReferenceList, preview_document_references,
)
from app.normatives.registry import RegistryResult
from app.core.schemas import (
    NormativeCreate, 
    NormativeUpdate, 
    NormativeOut
)

# Основной роутер для управления реестром
router = APIRouter(prefix="/normatives", tags=["normatives"])

# Роутер для извлечения и проверки (существующая логика)
extraction_router = APIRouter(tags=["normatives"])


# ==============================================================================
# 1. УЛУЧШЕННОЕ УПРАВЛЕНИЕ РЕЕСТРОМ (PR 1)
# ==============================================================================

@router.get("", response_model=list[NormativeOut])
def list_normatives(
    search: str | None = None, 
    status: str | None = None, 
    db: Session = Depends(get_db)
):
    """Получить список нормативов с возможностью поиска и фильтрации по статусу."""
    query = select(Normative)
    if search:
        pattern = f"%{search}%"
        query = query.where(or_(Normative.code.ilike(pattern), Normative.title.ilike(pattern)))
    if status:
        query = query.where(Normative.status == status)
    
    return [
        row for row in db.scalars(query.order_by(Normative.code)).all()
        if not is_ignored_reference(row.code)
    ]


@router.post("", response_model=NormativeOut, status_code=201)
def add_normative(payload: NormativeCreate, db: Session = Depends(get_db)):
    """Добавить новый норматив в реестр."""
    if is_ignored_reference(payload.code):
        raise HTTPException(422, "Ссылки IEC и EN не поддерживаются")
    code = normalize_code(payload.code)
    if any(normalize_code(item) == code for item in db.scalars(select(Normative.code))):
        raise HTTPException(409, "Норматив с таким обозначением уже существует")
    normative = Normative(**{**payload.model_dump(), "code": code})
    db.add(normative)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Норматив с таким обозначением уже существует")
    db.refresh(normative)
    return normative


@router.patch("/{normative_id}", response_model=NormativeOut)
def update_normative(normative_id: str, payload: NormativeUpdate, db: Session = Depends(get_db)):
    """Частичное обновление данных норматива (редактирование)."""
    normative = db.scalar(select(Normative).where(Normative.id == normative_id))
    if not normative:
        raise HTTPException(404, "Норматив не найден")
    
    # Обновляем только те поля, которые были переданы в запросе
    update_data = payload.model_dump(exclude_unset=True)
    if update_data.get("title", "") is None or update_data.get("status", "") is None:
        raise HTTPException(422, "Поля title и status не могут быть null")
    status_changed = (
        "status" in update_data and update_data["status"] != normative.status
    )
    source_changed = (
        "source_url" in update_data
        and update_data["source_url"] != normative.source_url
    )
    replacement_changed = ("replacement" in update_data and update_data["replacement"] != normative.replacement)
    for field, value in update_data.items():
        setattr(normative, field, value)
    # Manual status, replacement or URL changes invalidate the old proof.
    if status_changed or source_changed or replacement_changed:
        normative.checked_at = None
        normative.registry_status = None

    db.commit()
    db.refresh(normative)
    return normative


@router.delete("/{normative_id}", status_code=204)
def delete_normative(normative_id: str, db: Session = Depends(get_db)):
    """Безопасное удаление норматива. Запрещено, если он участвовал в проверках или замечаниях."""
    normative = db.scalar(select(Normative).where(Normative.id == normative_id))
    if not normative:
        raise HTTPException(404, "Норматив не найден")
    
    # Проверяем историю: есть ли записи верификации или замечания с этим кодом
    has_verification = db.scalar(
        select(NormativeVerification).where(NormativeVerification.code == normative.code).limit(1)
    )
    has_finding = db.scalar(
        select(Finding).where(
            Finding.module == "normatives", 
            Finding.explanation.ilike(f"%{normative.code}%")
        ).limit(1)
    )
    
    if has_verification or has_finding:
        raise HTTPException(
            409, 
            f"Невозможно удалить: норматив {normative.code} уже участвовал в проверках или замечаниях. История должна быть сохранена."
        )
    
    db.execute(delete(Normative).where(Normative.id == normative_id))
    db.commit()
    return None


@router.post("/check-code", response_model=RegistryResult)
def check_code(code: str = Query(min_length=1, max_length=128), db: Session = Depends(get_db)):
    """Refresh only this designation, without re-extracting any document."""
    try:
        with diagnostics.operation_trace("registry", "registry_check_code"):
            diagnostics.capture("operation", "request", {"code": code})
            result = refresh_registry_code(db, code)
            diagnostics.capture("operation", "response", result.model_dump(mode="json"))
            return result
    except LookupError as exc:
        raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Concurrent registry update; retry this code") from exc


@router.get("/{code}", response_model=NormativeOut)
def get_normative(code: str, db: Session = Depends(get_db)):
    """Получить норматив по его обозначению."""
    normative = next((row for row in db.scalars(select(Normative))
                      if normalize_code(row.code) == normalize_code(code)), None)
    if normative is None:
        raise HTTPException(404, "Normative not found")
    return normative


# ==============================================================================
# 2. СУЩЕСТВУЮЩАЯ ЛОГИКА ИЗВЛЕЧЕНИЯ И ПРОВЕРКИ (НЕ ТРОГАЕМ)
# ==============================================================================

@extraction_router.post("/documents/{document_id}/extract-facts", response_model=ExtractionResult)
def extract_facts(document_id: str, db: Session = Depends(get_db)):
    """Извлечь нормативные ссылки из документа с помощью DeepSeek."""
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    if db.get(Project, document.project_id).state == ReviewState.approved:
        raise HTTPException(409, "Approved project cannot be modified")
    with diagnostics.operation_trace(document.project_id, "normative_extract",
                                     document_id=document.id):
        diagnostics.capture("operation", "request", {"document_id": document.id})
        result = extract_normative_facts(db, document)
        diagnostics.capture("operation", "response", result.model_dump(mode="json"))
        return result


@extraction_router.get("/documents/{document_id}/normative-references", response_model=DocumentReferenceList)
def list_document_references(document_id: str, db: Session = Depends(get_db)):
    """Read saved references only. No extraction or external requests."""
    if db.get(Document, document_id) is None:
        raise HTTPException(404, "Document not found")
    return preview_document_references(db, document_id)


@extraction_router.post("/documents/{document_id}/check-normatives", response_model=VerificationReport)
def check_normatives(
    document_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_STANDARDS_BATCH, ge=1, le=MAX_STANDARDS_BATCH),
    refresh: bool = Query(default=False),
    code: str | None = Query(default=None, min_length=1, max_length=128),
    db: Session = Depends(get_db),
):
    """Проверить порцию по локальному реестру; refresh принудительно проверяет Росстандарт."""
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    if db.get(Project, document.project_id).state == ReviewState.approved:
        raise HTTPException(409, "Approved project cannot be modified")
    if code is not None and offset != 0:
        raise HTTPException(422, "A single-code check requires offset=0")
    try:
        with diagnostics.operation_trace(document.project_id, "normative_check",
                                         document_id=document.id):
            diagnostics.capture("operation", "request", {
                "document_id": document.id, "offset": offset, "limit": limit,
                "refresh": refresh, "code": code,
            })
            result = check_document_standards(db, document, offset=offset, limit=limit,
                                              refresh=refresh or code is not None, only_code=code)
            diagnostics.capture("operation", "response", result.model_dump(mode="json"))
            return result
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc