import enum
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import JSON, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Boolean
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.core.types import RequirementCategory, RequirementStatus, Vector384


def now():
    return datetime.now(timezone.utc)


def new_id():
    return str(uuid4())


class DocumentKind(str, enum.Enum):
    tu = "tu"
    znp = "znp"
    other = "other"


class ReviewStatus(str, enum.Enum):
    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"


class ReviewState(str, enum.Enum):
    draft = "draft"
    approved = "approved"


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255))
    state: Mapped[ReviewState] = mapped_column(Enum(ReviewState), default=ReviewState.draft)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    documents: Mapped[list["Document"]] = relationship(back_populates="project")


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[DocumentKind] = mapped_column(Enum(DocumentKind))
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(128))
    normative_extraction_completed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    extraction_version: Mapped[str] = mapped_column(String(32), default="ocr-v2", server_default="ocr-v1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    project: Mapped[Project] = relationship(back_populates="documents")
    fragments: Mapped[list["Fragment"]] = relationship(back_populates="document", cascade="all, delete-orphan")
    chunks: Mapped[list["Chunk"]] = relationship(back_populates="document", cascade="all, delete-orphan")
    facts: Mapped[list["Fact"]] = relationship(back_populates="document", cascade="all, delete-orphan")


class Fragment(Base):
    __tablename__ = "fragments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    page: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    block_type: Mapped[str] = mapped_column(String(32), default="paragraph", server_default="page")
    section_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    # DOCX table identity from extraction, not a user-facing section label.
    # Historical fragments are NULL until reindexed from their original file.
    container_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bbox: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    extraction_method: Mapped[str] = mapped_column(String(16), default="text", server_default="legacy")
    document: Mapped[Document] = relationship(back_populates="fragments")
    chunk_sources: Mapped[list["ChunkSource"]] = relationship(back_populates="fragment")
    fact_evidence: Mapped[list["FactEvidence"]] = relationship(back_populates="fragment")


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (UniqueConstraint("document_id", "position", name="uq_chunks_document_position"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    page_start: Mapped[int] = mapped_column(Integer)
    page_end: Mapped[int] = mapped_column(Integer)
    section_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[str | None] = mapped_column(Vector384(), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    chunking_version: Mapped[str] = mapped_column(String(32), default="chunks-v1", server_default="chunks-v1")
    document: Mapped[Document] = relationship(back_populates="chunks")
    sources: Mapped[list["ChunkSource"]] = relationship(back_populates="chunk", cascade="all, delete-orphan", order_by="ChunkSource.position")


class ChunkSource(Base):
    __tablename__ = "chunk_sources"
    __table_args__ = (UniqueConstraint("chunk_id", "position", name="uq_chunk_sources_order"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), index=True)
    fragment_id: Mapped[str] = mapped_column(ForeignKey("fragments.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    chunk: Mapped[Chunk] = relationship(back_populates="sources")
    fragment: Mapped[Fragment] = relationship(back_populates="chunk_sources")


class Fact(Base):
    __tablename__ = "facts"
    __table_args__ = (Index("ix_facts_document_type", "document_id", "fact_type"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    fact_type: Mapped[str] = mapped_column(String(96))
    value: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    extraction_version: Mapped[str] = mapped_column(String(64), default="manual", server_default="manual")
    review_status: Mapped[ReviewStatus] = mapped_column(Enum(ReviewStatus), default=ReviewStatus.pending)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    document: Mapped[Document] = relationship(back_populates="facts")
    evidence: Mapped[list["FactEvidence"]] = relationship(back_populates="fact", cascade="all, delete-orphan")


class FactEvidence(Base):
    __tablename__ = "fact_evidence"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    fact_id: Mapped[str] = mapped_column(ForeignKey("facts.id", ondelete="CASCADE"), index=True)
    fragment_id: Mapped[str] = mapped_column(ForeignKey("fragments.id"), index=True)
    quote: Mapped[str] = mapped_column(Text)
    fact: Mapped[Fact] = relationship(back_populates="evidence")
    fragment: Mapped[Fragment] = relationship(back_populates="fact_evidence")


class Normative(Base):
    __tablename__ = "normatives"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    registry_status: Mapped[str | None] = mapped_column(String(128), nullable=True)
    replacement: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)



class NormativeVerification(Base):
    """Last observed official status for a standard in a particular document.

    An unknown lookup overwrites an older snapshot: stale official results
    must never masquerade as a fresh verification.
    """
    __tablename__ = "normative_verifications"
    __table_args__ = (
        UniqueConstraint("document_id", "code", name="uq_normative_verifications_document_code"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(128))
    reference_kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="unknown")
    registry_status: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    replacement: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Finding(Base):
    __tablename__ = "findings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    module: Mapped[str] = mapped_column(String(32))
    type: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    explanation: Mapped[str] = mapped_column(Text)
    suggested_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    review_status: Mapped[ReviewStatus] = mapped_column(Enum(ReviewStatus), default=ReviewStatus.pending)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TURequirement(Base):
    __tablename__ = "tu_requirements"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    clause_number: Mapped[str] = mapped_column(String(32))
    category: Mapped[RequirementCategory] = mapped_column(Enum(RequirementCategory))
    text: Mapped[str] = mapped_column(Text)
    fragment_id: Mapped[str | None] = mapped_column(
        ForeignKey("fragments.id"), index=True, nullable=True
    )
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RequirementVerification(Base):
    __tablename__ = "requirement_verifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    requirement_id: Mapped[str] = mapped_column(ForeignKey("tu_requirements.id"), index=True)
    znp_document_id: Mapped[str | None] = mapped_column(ForeignKey("documents.id"), index=True, nullable=True)
    status: Mapped[RequirementStatus] = mapped_column(Enum(RequirementStatus))
    method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    matched_znp_clause_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    matched_znp_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    matched_znp_fragment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    matched_znp_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tu_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    znp_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    validation_details: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    is_confirmed_by_human: Mapped[bool] = mapped_column(Boolean, default=False)
    human_override_status: Mapped[RequirementStatus | None] = mapped_column(Enum(RequirementStatus), nullable=True)
    human_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)




class RequirementAnalysis(Base):
    """Completed nonempty comparison of immutable uploaded documents."""
    __tablename__ = "requirement_analyses"
    tu_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), primary_key=True)
    znp_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), primary_key=True)
    requirement_ids: Mapped[list] = mapped_column(JSON)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class ComparisonPair(Base):
    """A requested TU/ZnP pair, independent of the number of analysis runs."""
    __tablename__ = "comparison_pairs"
    __table_args__ = (
        UniqueConstraint("project_id", "tu_document_id", "znp_document_id", name="uq_comparison_project_pair"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    tu_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    znp_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    runs: Mapped[list["ComparisonRun"]] = relationship(
        back_populates="pair", cascade="all, delete-orphan",
        order_by="ComparisonRun.created_at",
    )


class ComparisonRun(Base):
    """Snapshot of a completed analysis; earlier snapshots are not overwritten."""
    __tablename__ = "comparison_runs"
    __table_args__ = (
        UniqueConstraint("operation_job_id", "pair_id", name="uq_comparison_run_job_pair"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    pair_id: Mapped[str] = mapped_column(ForeignKey("comparison_pairs.id", ondelete="CASCADE"), index=True)
    operation_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("operation_jobs.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    result: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pair: Mapped[ComparisonPair] = relationship(back_populates="runs")


class OperationJob(Base):
    """Server-side progress for operations that outlive the browser request."""
    __tablename__ = "operation_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(64), default="queued")
    message: Mapped[str] = mapped_column(String(255), default="Ожидает выполнения")
    params: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    result: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress_current: Mapped[int | None] = mapped_column(Integer, nullable=True)
    progress_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pause_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ComparisonLLMCheckpoint(Base):
    """One durable LLM call identity per comparison operation.

    A sent call without saved response is intentionally ambiguous: the
    provider might already have processed and billed it.
    """
    __tablename__ = "comparison_llm_checkpoints"
    __table_args__ = (
        UniqueConstraint("job_id", "fingerprint", name="uq_comparison_llm_checkpoint"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("operation_jobs.id", ondelete="CASCADE"), index=True,
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    response: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_reserved: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_in_flight: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    usage_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reserved_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now, onupdate=now,
    )


class ComparisonAtomReview(Base):
    """Independent AI review of one saved ZnP atom; never mutates a run's verdict."""
    __tablename__ = "comparison_atom_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("comparison_runs.id", ondelete="CASCADE"), index=True,
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("operation_jobs.id", ondelete="CASCADE"), unique=True,
    )
    atom_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    result: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class BenchmarkRun(Base):
    """Immutable completed benchmark report, separate from comparison projects."""
    __tablename__ = "benchmark_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    dataset_id: Mapped[str] = mapped_column(String(128), nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    git_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    report: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)
