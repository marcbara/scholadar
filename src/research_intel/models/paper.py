from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    REAL,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from research_intel.models.base import Base
from research_intel.models.enums import (
    DuplicateCandidateStatus,
    IngestionStatus,
    NormalizationStatus,
)


class Paper(Base):
    __tablename__ = "papers"
    __table_args__ = (
        CheckConstraint(
            f"ingestion_status IN {tuple(s.value for s in IngestionStatus)}",
            name="ck_papers_ingestion_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    abstract: Mapped[str | None] = mapped_column(Text)
    publication_date: Mapped[date | None] = mapped_column(Date)
    first_seen_date: Mapped[date] = mapped_column(Date, server_default=func.current_date(), nullable=False)
    venue: Mapped[str | None] = mapped_column(Text)
    doi: Mapped[str | None] = mapped_column(Text)
    arxiv_id: Mapped[str | None] = mapped_column(Text)
    openalex_id: Mapped[str | None] = mapped_column(Text)
    cited_by_count: Mapped[int | None] = mapped_column(Integer)
    is_duplicate_of: Mapped[int | None] = mapped_column(ForeignKey("papers.id"))
    ingestion_status: Mapped[str] = mapped_column(
        Text, nullable=False, default=IngestionStatus.INGESTED.value
    )
    full_text_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SourceRecord(Base):
    """Raw staging committed before normalization; links after normalization."""

    __tablename__ = "source_records"
    __table_args__ = (
        UniqueConstraint("source", "source_native_id", "metadata_hash", name="uq_source_records_revision"),
        UniqueConstraint("id", "source", "source_native_id", name="uq_source_records_id_source_native"),
        CheckConstraint(
            f"normalization_status IN {tuple(s.value for s in NormalizationStatus)}",
            name="ck_source_records_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_native_id: Mapped[str] = mapped_column(Text, nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    raw_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False)
    metadata_hash: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str | None] = mapped_column(Text)
    normalization_status: Mapped[str] = mapped_column(
        Text, nullable=False, default=NormalizationStatus.PENDING.value
    )
    normalization_error: Mapped[str | None] = mapped_column(Text)
    paper_id: Mapped[int | None] = mapped_column(ForeignKey("papers.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class NormalizationAttempt(Base):
    """Full audit history of normalization attempts (review round 2, #3).

    source_records.normalization_error is only the denormalized latest error;
    this table is the append-only record of every attempt.
    """

    __tablename__ = "normalization_attempts"
    __table_args__ = (
        CheckConstraint("status IN ('normalized', 'failed')", name="ck_norm_attempts_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_record_id: Mapped[int] = mapped_column(
        ForeignKey("source_records.id"), nullable=False
    )
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)


class PaperSource(Base):
    """Canonical source identity AFTER normalization — NOT the raw ingestion
    queue (raw revisions live in SourceRecord). One row per (source, native id).
    """

    __tablename__ = "paper_sources"
    __table_args__ = (
        UniqueConstraint("source", "source_native_id", name="uq_paper_sources_source_native"),
        # Composite FK: latest_record_id must belong to THIS (source, native id),
        # not merely to any staging row (integrity hardening, review round 2).
        ForeignKeyConstraint(
            ["latest_record_id", "source", "source_native_id"],
            ["source_records.id", "source_records.source", "source_records.source_native_id"],
            name="fk_paper_sources_latest_record",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_native_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    latest_record_id: Mapped[int] = mapped_column(Integer, nullable=False)


class DuplicateCandidate(Base):
    """Fuzzy matches are recorded for resolution and never auto-merged."""

    __tablename__ = "duplicate_candidates"
    __table_args__ = (
        UniqueConstraint("paper_a_id", "paper_b_id", "match_method", name="uq_dup_candidate_pair_method"),
        CheckConstraint("paper_a_id < paper_b_id", name="ck_dup_candidate_ordered_pair"),
        CheckConstraint(
            f"status IN {tuple(s.value for s in DuplicateCandidateStatus)}",
            name="ck_dup_candidate_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_a_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    paper_b_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    match_method: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float] = mapped_column(REAL, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default=DuplicateCandidateStatus.OPEN.value
    )
    decided_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    openalex_id: Mapped[str | None] = mapped_column(Text, unique=True)
    orcid: Mapped[str | None] = mapped_column(Text)


class PaperAuthor(Base):
    __tablename__ = "paper_authors"

    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id"), primary_key=True)
    author_position: Mapped[int | None] = mapped_column(Integer)


class Citation(Base):
    __tablename__ = "citations"

    citing_paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    cited_openalex_id: Mapped[str] = mapped_column(Text, primary_key=True)
    cited_paper_id: Mapped[int | None] = mapped_column(ForeignKey("papers.id"))


class PaperTopic(Base):
    __tablename__ = "paper_topics"

    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    topic: Mapped[str] = mapped_column(Text, primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    score: Mapped[float | None] = mapped_column(REAL)
