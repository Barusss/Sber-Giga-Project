from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from dataclasses import dataclass
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field


from app.core.types import RequirementCategory, RequirementStatus


@dataclass(frozen=True)
class AtomSource:
    fragment_id: str
    page: int
    start_offset: int
    end_offset: int
    text: str


class TURequirement(BaseModel):
    id: str
    clause_number: str
    category: RequirementCategory
    text: str
    fragment_id: Optional[str] = None
    page: Optional[int] = None
    fragment_text: Optional[str] = None
    section_path: Optional[str] = None
    sources: List[dict] = Field(default_factory=list)
    context_sources: List[dict] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class ZNPClause(BaseModel):
    id: str
    clause_number: str
    text: str
    fragment_id: Optional[str] = None
    page: Optional[int] = None
    fragment_text: Optional[str] = None
    section_path: Optional[str] = None
    sources: List[dict] = Field(default_factory=list)
    context_sources: List[dict] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class LLMVerificationDecision(BaseModel):
    status: RequirementStatus
    similarity_score: float
    matched_znp_clause_id: Optional[str] = None
    tu_quote: Optional[str] = None
    znp_quote: Optional[str] = None
    reasoning: Optional[str] = None
    method: Optional[str] = None
    channels: List[str] = Field(default_factory=list)
    validation_details: Optional[dict] = None


class RequirementCheckItem(BaseModel):
    id: str
    requirement: TURequirement
    status: RequirementStatus
    automatic_status: Optional[RequirementStatus] = None
    confidence_score: float
    matched_clause: Optional[ZNPClause] = None
    tu_quote: Optional[str] = None
    znp_quote: Optional[str] = None
    reasoning: Optional[str] = None
    is_confirmed_by_human: bool = False
    human_comment: Optional[str] = None
    human_override_status: Optional[RequirementStatus] = None
    tu_fragment_id: Optional[str] = None
    tu_page: Optional[int] = None
    tu_fragment_text: Optional[str] = None
    znp_fragment_id: Optional[str] = None
    znp_page: Optional[int] = None
    znp_fragment_text: Optional[str] = None
    channels: List[str] = Field(default_factory=list)
    method: Optional[str] = None
    validation_details: Optional[dict] = None


    @computed_field
    @property
    def assessment(self) -> dict:
        from app.requirements.assessment import classify_assessment
        return classify_assessment({
            "status": self.status, "automatic_status": self.automatic_status,
            "is_confirmed_by_human": self.is_confirmed_by_human,
            "validation_details": self.validation_details,
        })


class CheckRequirementsRequest(BaseModel):
    tu_requirements: List[TURequirement]
    znp_clauses: List[ZNPClause]


def requirement_stats(statuses: Iterable[RequirementStatus | str]) -> dict[str, int]:
    counts = Counter(statuses)
    return {
        **{status.value: counts[status.value] for status in RequirementStatus},
        "total": sum(counts.values()),
    }


class CheckRequirementsResponse(BaseModel):
    checked_requirements: List[RequirementCheckItem]
    stats: dict  # Например: {"fulfilled": 5, "missing": 2, "needs_review": 3}
    trace_info: Optional[dict] = None


class ConfirmRequirementRequest(BaseModel):
    requirement_id: str
    verification_id: str | None = None
    znp_document_id: str | None = None
    status: RequirementStatus
    comment: Optional[str] = None


class AnalyzeProjectRequirementsRequest(BaseModel):
    """Сверка документов проекта: ТУ и ЗнП выбираются автоматически по kind."""

    project_id: str
    tu_document_id: Optional[str] = None
    znp_document_id: Optional[str] = None
    force: bool = False
    test_mode: bool = False
    preview_znp_source_id: Optional[str] = None
    allow_incomplete_sources: bool = False


# REST schemas for the persisted DPazY models (manual storage and human review).
class TURequirementCreate(BaseModel):
    document_id: str
    clause_number: str = Field(min_length=1, max_length=32)
    category: RequirementCategory
    text: str = Field(min_length=1)


class TURequirementOut(TURequirementCreate):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    created_at: datetime


class RequirementVerificationOut(BaseModel):
    method: str | None = None
    znp_document_id: str | None = None
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    requirement_id: str
    status: RequirementStatus
    confidence_score: float | None
    matched_znp_clause_number: str | None
    matched_znp_text: str | None
    tu_quote: str | None
    znp_quote: str | None
    reasoning: str | None
    is_confirmed_by_human: bool
    human_override_status: RequirementStatus | None
    human_comment: str | None
    created_at: datetime
    updated_at: datetime
