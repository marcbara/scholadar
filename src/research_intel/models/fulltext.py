"""Optional full-text acquisition and extraction audit tables.

Full text enriches a user-selected paper; it is not a prerequisite for the
radar and is not used to run an automated scientific-verification gate.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from research_intel.models.base import Base
from research_intel.models.enums import (
    DocumentAcquisitionStatus,
    DocumentIdentityStatus,
    DocumentSourceKind,
    DocumentVersionKind,
    TextExtractionStatus,
)


class PaperDocument(Base):
    __tablename__ = "paper_documents"
    __table_args__ = (
        UniqueConstraint("paper_id", "content_sha256", name="uq_paper_documents_paper_content"),
        CheckConstraint(
            f"source_kind IN {tuple(item.value for item in DocumentSourceKind)}",
            name="ck_paper_documents_source_kind",
        ),
        CheckConstraint(
            f"version_kind IN {tuple(item.value for item in DocumentVersionKind)}",
            name="ck_paper_documents_version_kind",
        ),
        CheckConstraint(
            f"identity_status IN {tuple(item.value for item in DocumentIdentityStatus)}",
            name="ck_paper_documents_identity_status",
        ),
        CheckConstraint(
            f"extraction_status IN {tuple(item.value for item in TextExtractionStatus)}",
            name="ck_paper_documents_extraction_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    source_kind: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    version_kind: Mapped[str] = mapped_column(Text, nullable=False)
    identity_status: Mapped[str] = mapped_column(Text, nullable=False)
    identity_evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    media_type: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    local_path: Mapped[str] = mapped_column(Text, nullable=False)
    license: Mapped[str | None] = mapped_column(Text)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    extraction_status: Mapped[str] = mapped_column(Text, nullable=False)
    extraction_error: Mapped[str | None] = mapped_column(Text)
    extraction_version: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None] = mapped_column(Integer)
    extracted_text_sha256: Mapped[str | None] = mapped_column(Text)
    extracted_char_count: Mapped[int | None] = mapped_column(BigInteger)
    extraction_quality: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaperDocumentFetchAttempt(Base):
    __tablename__ = "paper_document_fetch_attempts"
    __table_args__ = (
        CheckConstraint(
            f"source_kind IN {tuple(item.value for item in DocumentSourceKind)}",
            name="ck_fetch_attempts_source_kind",
        ),
        CheckConstraint(
            f"status IN {tuple(item.value for item in DocumentAcquisitionStatus)}",
            name="ck_fetch_attempts_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    source_kind: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    content_type: Mapped[str | None] = mapped_column(Text)
    content_length: Mapped[int | None] = mapped_column(BigInteger)
    paper_document_id: Mapped[int | None] = mapped_column(ForeignKey("paper_documents.id"))
    error: Mapped[str | None] = mapped_column(Text)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaperDocumentPage(Base):
    __tablename__ = "paper_document_pages"
    __table_args__ = (CheckConstraint("page_number >= 1", name="ck_pages_page_number_positive"),)

    paper_document_id: Mapped[int] = mapped_column(
        ForeignKey("paper_documents.id"), primary_key=True
    )
    page_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    detected_headings: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


__all__ = ["PaperDocument", "PaperDocumentFetchAttempt", "PaperDocumentPage"]
