"""Compare extracted normative references with live Rosstandart registry cards.

Only a verified Rosstandart response can establish active/obsolete status.
Local registry records remain lookup hints, never fresh official evidence.
GOST cards (/gost) and SP cards (/sp) are read through the same verification
pipeline; a designation without a confirmed registry section stays unknown.
"""
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.models import (
    Document, Fact, FactEvidence, Finding, Normative, NormativeVerification, ReviewStatus, now,
)
from app.normatives.extraction import is_ignored_reference, normalize_code
from app.normatives.registry import RegistryResult, RosstandartClient, standard_kind

DEFAULT_STANDARDS_BATCH = 5
MAX_STANDARDS_BATCH = 10
FINDING_TYPE = "obsolete_normative"


class StandardCheck(BaseModel):
    code: str
    reference_kind: str
    status: str
    registry_status: str | None
    replacement: str | None
    title: str | None
    source_url: str | None
    checked_at: datetime | None
    pages: list[int]
    reason: str | None
    source: str | None  # "local" | "rosstandart" | "unknown"
    registry_kind: str | None = None  # "gost" | "sp" | None (не проверяется по Росстандарту)
    official_reason: str | None = None


class VerificationReport(BaseModel):
    document_id: str
    total: int
    active: int
    obsolete: int
    unknown: int
    findings_created: int
    findings_already_existing: int
    checked: list[StandardCheck]
    document_total: int
    offset: int
    next_offset: int | None


def finding_key(finding: Finding, document_id: str, code: str) -> bool:
    if finding.module != "normatives" or finding.type != FINDING_TYPE:
        return False
    return any(
        item.get("document_id") == document_id and item.get("normative_code") == code
        for item in finding.evidence if isinstance(item, dict)
    )


def is_ignored_legacy_finding(finding: Finding) -> bool:
    """Preserve old findings; only exclusively unsupported references are out of scope."""
    return (finding.module == "normatives" and finding.type == FINDING_TYPE
            and isinstance(finding.evidence, list) and bool(finding.evidence)
            and all(isinstance(item, dict) and is_ignored_reference(item.get("normative_code"))
                    for item in finding.evidence))


def _store_confirmed(db: Session, code: str, official: RegistryResult,
                     local_normative: Normative | None) -> Normative:
    if local_normative is None:
        local_normative = Normative(code=code, title=official.title or code)
        db.add(local_normative)
    local_normative.title = official.title or local_normative.title
    local_normative.status = official.status
    local_normative.registry_status = official.registry_status
    local_normative.replacement = official.replacement
    local_normative.source_url = official.source_url
    local_normative.checked_at = official.checked_at
    return local_normative


def _confirmed(official: RegistryResult, code: str) -> bool:
    return (official.code == code and official.status in {"active", "obsolete"}
            and bool(official.source_url) and official.checked_at is not None)


def refresh_registry_code(db: Session, code: str, registry=None) -> RegistryResult:
    """Check one designation only; do not modify any document snapshots."""
    code = normalize_code(code)
    rows = [row for row in db.scalars(select(Normative))
            if normalize_code(row.code) == code]
    if len(rows) > 1:
        raise LookupError("Ambiguous local normative designation")
    hint = rows[0].source_url if rows else None
    db.commit()  # release the connection during external I/O
    official = (registry or RosstandartClient()).lookup(code, source_url=hint)
    if _confirmed(official, code):
        # Re-read after the network request: another check may have saved it.
        rows = [row for row in db.scalars(select(Normative))
                if normalize_code(row.code) == code]
        if len(rows) > 1:
            raise LookupError("Ambiguous local normative designation")
        _store_confirmed(db, code, official, rows[0] if rows else None)
        db.commit()
    return official


def document_references(db: Session, document_id: str) -> dict[str, list[Fact]]:
    """Shared scope for preview and verification; never enumerate registry codes."""
    facts = db.scalars(
        select(Fact).where(
            Fact.document_id == document_id,
            Fact.fact_type == "normative_reference",
            Fact.review_status != ReviewStatus.rejected,
        ).options(selectinload(Fact.evidence).selectinload(FactEvidence.fragment))
    ).all()

    # Only references saved for this document are eligible.
    grouped: dict[str, list[Fact]] = {}
    for fact in facts:
        if not isinstance(fact.value, dict):
            continue
        code = fact.value.get("code")
        if isinstance(code, str) and code.strip() and not is_ignored_reference(code):
            grouped.setdefault(normalize_code(code), []).append(fact)

    return grouped


class DocumentReferenceList(BaseModel):
    document_id: str
    codes: list[str]
    official_codes: list[str]


def preview_document_references(db: Session, document_id: str) -> DocumentReferenceList:
    codes = sorted(document_references(db, document_id))
    return DocumentReferenceList(document_id=document_id, codes=codes,
                                 official_codes=[code for code in codes if standard_kind(code)])


def check_document_standards(
    db: Session, document: Document, registry: RosstandartClient | None = None,
    offset: int = 0, limit: int = DEFAULT_STANDARDS_BATCH, refresh: bool = False,
    only_code: str | None = None,
) -> VerificationReport:
    """Verify a bounded batch of sorted codes using local-first status with traceable provenance.

    The client follows next_offset, preserving each committed batch. Even
    when the source document references hundreds of codes, no individual
    request performs an unbounded number of external registry lookups.
    """
    if offset < 0 or not 1 <= limit <= MAX_STANDARDS_BATCH:
        raise ValueError("Invalid normative verification batch")
    grouped = document_references(db, document.id)

    if only_code is not None:
        code = normalize_code(only_code)
        if code not in grouped:
            raise LookupError("Normative reference not found in document")
        grouped = {code: grouped[code]}

    document_total = len(grouped)
    selected_codes = sorted(grouped)[offset:offset + limit]
    next_offset = offset + len(selected_codes)
    if next_offset >= document_total:
        next_offset = None

    # Кэш локального реестра
    local_cache = {}
    ambiguous_codes = set()
    for row in db.scalars(select(Normative).order_by(Normative.code)).all():
        key = normalize_code(row.code)
        if key in local_cache:
            ambiguous_codes.add(key)
        if key not in local_cache or row.code == key:
            local_cache[key] = row

    # Кэш предыдущих проверок
    snapshots = {
        row.code: row for row in db.scalars(
            select(NormativeVerification).where(NormativeVerification.document_id == document.id)
        ).all()
    }

    existing_findings = db.scalars(
        select(Finding).where(
            Finding.project_id == document.project_id,
            Finding.module == "normatives",
            Finding.type == FINDING_TYPE,
        )
    ).all()

    # The read phase has finished and there are no writes yet. Release the
    # checked-out connection before slow external Rosstandart requests.
    # SessionLocal uses expire_on_commit=False and the evidence relationships
    # above were eagerly loaded; all later updates are flushed at the end.
    db.commit()

    registry = registry or RosstandartClient()
    checked = []
    created = found = 0

    for code in selected_codes:
        appearances = grouped[code]
        role = "informative"
        if any(f.value.get("reference_kind") != "informative" for f in appearances):
            role = "normative"

        evidence = []
        seen = set()
        for fact in appearances:
            for item in fact.evidence:
                key = (item.fragment_id, item.quote)
                if key in seen:
                    continue
                seen.add(key)
                evidence.append({
                    "document_id": document.id,
                    "fragment_id": item.fragment_id,
                    "page": item.fragment.page,
                    "quote": item.quote,
                    "normative_code": code,
                })
        pages = sorted({entry["page"] for entry in evidence})

        # The local registry is the primary source when it already contains a
        # usable status. This keeps verification available during Rosstandart
        # outages; missing/unknown entries still go to the official registry.
        # GOST and SP are handled identically; SNiP and bare codes simply have
        # no official section and fall through to "unknown".
        local_normative = local_cache.get(code)
        local_status = local_normative.status if local_normative else None
        local_usable = local_status in {"active", "obsolete"} and code not in ambiguous_codes

        official: RegistryResult | None = None
        if local_usable and not refresh:
            final_status = local_status
            source = "local"
            registry_status = local_normative.registry_status
            final_replacement = local_normative.replacement
            final_title = local_normative.title
            final_source_url = local_normative.source_url
            checked_at = local_normative.checked_at
            reason = "local_registry_hit"
        else:
            hint = local_normative.source_url if local_normative and code not in ambiguous_codes else None
            official = registry.lookup(code, source_url=hint)
            confirmed = _confirmed(official, code)
            if confirmed:
                final_status = official.status
                source = "rosstandart"
                registry_status = official.registry_status
                final_replacement = official.replacement
                final_title = official.title or (
                    local_normative.title if local_normative else None
                )
                final_source_url = official.source_url
                checked_at = official.checked_at
                reason = official.reason

                # Persist the confirmed card so subsequent checks can work
                # offline without inventing a fresh timestamp.
                if code not in ambiguous_codes:
                    local_cache[code] = _store_confirmed(db, code, official, local_normative)
            elif local_usable:
                # A forced refresh failed: keep the archived record instead of
                # dropping to unknown, but label why it was used.
                final_status = local_status
                source = "local"
                registry_status = local_normative.registry_status
                final_replacement = local_normative.replacement
                final_title = local_normative.title
                final_source_url = local_normative.source_url
                checked_at = local_normative.checked_at
                reason = "refresh_failed_local_fallback"
            else:
                final_status = "unknown"
                source = "unknown"
                registry_status = official.registry_status
                final_replacement = None
                final_title = (
                    local_normative.title if local_normative else official.title
                )
                final_source_url = None
                checked_at = None
                reason = official.reason or "official_verification_unavailable"

        checked.append(StandardCheck(
            code=code,
            reference_kind=role,
            status=final_status,
            registry_status=registry_status,
            replacement=final_replacement,
            title=final_title,
            source_url=final_source_url,
            checked_at=checked_at,
            pages=pages,
            reason=reason,
            source=source,
            registry_kind=standard_kind(code),
            official_reason=official.reason if official is not None else None,
        ))

        # Обновляем snapshot проверки
        snapshot = snapshots.get(code)
        if snapshot is None:
            snapshot = NormativeVerification(document_id=document.id, code=code)
            db.add(snapshot)
            snapshots[code] = snapshot
        snapshot.reference_kind = role
        snapshot.status = final_status
        snapshot.registry_status = registry_status
        snapshot.title = final_title
        snapshot.replacement = final_replacement
        snapshot.source_url = final_source_url
        snapshot.checked_at = checked_at
        snapshot.attempted_at = now()
        snapshot.reason = reason
        snapshot.source = source

        already = next(
            (item for item in existing_findings if finding_key(item, document.id, code)),
            None,
        )
        if already is not None and already.review_status != ReviewStatus.pending:
            found += 1
            continue
        if final_status != "obsolete" or not evidence:
            if already is not None:
                db.delete(already)
                existing_findings.remove(already)
            continue

        replacement_text = f" Замена по реестру: {final_replacement}." if final_replacement else ""
        provenance = (
            "официальный статус (Росстандарт)"
            if source == "rosstandart"
            else "статус по локальному реестру"
        )
        checked_text = (
            f" Дата подтверждения: {checked_at:%d.%m.%Y}."
            if checked_at else " Дата подтверждения не указана."
        )
        explanation = (
            f"Упоминание {code}: {provenance} «{registry_status or final_status}»."
            f"{replacement_text}{checked_text} Источник: {final_source_url or 'не указан'}"
        )

        if role == "informative":
            guidance = (
                "Ссылка носит справочный характер. Проверьте необходимость "
                "её обновления; замена не обязательна автоматически."
            )
        elif final_replacement:
            guidance = (
                f"Проверьте применимость {final_replacement} вместо {code} "
                "и необходимость изменения ссылки в документе. Решение принимает эксперт."
            )
        else:
            guidance = (
                f"Для {code} замена не указана. "
                "Определите действующий нормативный документ и оцените необходимость изменения ссылки. "
                "Решение принимает эксперт."
            )

        if already is None:
            already = Finding(project_id=document.project_id, module="normatives", type=FINDING_TYPE)
            db.add(already)
            existing_findings.append(already)
            created += 1
        else:
            found += 1
        already.severity = "info" if role == "informative" else "warning"
        already.explanation = explanation
        already.suggested_action = guidance
        already.evidence = evidence

    db.commit()
    return VerificationReport(
        document_id=document.id,
        total=len(checked),
        active=sum(item.status == "active" for item in checked),
        obsolete=sum(item.status == "obsolete" for item in checked),
        unknown=sum(item.status == "unknown" for item in checked),
        findings_created=created,
        findings_already_existing=found,
        checked=checked,
        document_total=document_total,
        offset=offset,
        next_offset=next_offset,
    )
