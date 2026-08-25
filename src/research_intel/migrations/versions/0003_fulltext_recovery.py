"""Full-text acquisition/extraction/evidence schema
(PHASE1_FULLTEXT_RECOVERY_PLAN.md §4). Adds paper_documents,
paper_document_fetch_attempts, paper_document_pages, paper_analysis_evidence,
and extends paper_analyses with scope/document/evidence-coverage columns.
Does not edit migrations 0001/0002; all historical paper_analyses rows are
preserved and backfilled analysis_scope='abstract_only' via column default.

Revision ID: 0003
Revises: 0002
Create Date: 2026-08-21

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ============ paper_documents (§4.1) ============
    op.create_table(
        "paper_documents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text()),
        sa.Column("version_kind", sa.Text(), nullable=False),
        sa.Column("identity_status", sa.Text(), nullable=False),
        sa.Column("identity_evidence", JSONB(), nullable=False, server_default="{}"),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("local_path", sa.Text(), nullable=False),
        sa.Column("license", sa.Text()),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("extraction_status", sa.Text(), nullable=False),
        sa.Column("extraction_error", sa.Text()),
        sa.Column("extraction_version", sa.Text()),
        sa.Column("page_count", sa.Integer()),
        sa.Column("extracted_text_sha256", sa.Text()),
        sa.Column("extracted_char_count", sa.BigInteger()),
        sa.Column("extraction_quality", JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("paper_id", "content_sha256", name="uq_paper_documents_paper_content"),
        sa.CheckConstraint(
            "source_kind IN ('arxiv','openalex_oa','manual')", name="ck_paper_documents_source_kind"
        ),
        sa.CheckConstraint(
            "version_kind IN ('published','accepted_manuscript','preprint','unknown')",
            name="ck_paper_documents_version_kind",
        ),
        sa.CheckConstraint(
            "identity_status IN ('verified','needs_review','rejected')",
            name="ck_paper_documents_identity_status",
        ),
        sa.CheckConstraint(
            "extraction_status IN ('pending','extracted','failed','insufficient_text','document_too_large')",
            name="ck_paper_documents_extraction_status",
        ),
    )
    op.create_index("ix_paper_documents_paper", "paper_documents", ["paper_id"])
    op.create_index(
        "ix_paper_documents_paper_extraction_status",
        "paper_documents",
        ["paper_id", "extraction_status"],
    )

    # ============ paper_document_fetch_attempts (§4.2) ============
    op.create_table(
        "paper_document_fetch_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text()),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("http_status", sa.Integer()),
        sa.Column("content_type", sa.Text()),
        sa.Column("content_length", sa.BigInteger()),
        sa.Column("paper_document_id", sa.BigInteger(), sa.ForeignKey("paper_documents.id")),
        sa.Column("error", sa.Text()),
        sa.Column("attempted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "source_kind IN ('arxiv','openalex_oa','manual')", name="ck_fetch_attempts_source_kind"
        ),
        sa.CheckConstraint(
            "status IN ('pending','downloaded','unavailable','failed','identity_unverified')",
            name="ck_fetch_attempts_status",
        ),
    )
    op.create_index(
        "ix_fetch_attempts_paper_attempted", "paper_document_fetch_attempts", ["paper_id", "attempted_at"]
    )

    # ============ paper_document_pages (§4.3) ============
    op.create_table(
        "paper_document_pages",
        sa.Column(
            "paper_document_id", sa.BigInteger(), sa.ForeignKey("paper_documents.id"), primary_key=True
        ),
        sa.Column("page_number", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("text_sha256", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("detected_headings", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.CheckConstraint("page_number >= 1", name="ck_pages_page_number_positive"),
    )

    # ============ extend paper_analyses (§4.4) ============
    op.add_column(
        "paper_analyses",
        sa.Column("analysis_scope", sa.Text(), nullable=False, server_default="abstract_only"),
    )
    op.add_column(
        "paper_analyses",
        sa.Column("paper_document_id", sa.BigInteger(), sa.ForeignKey("paper_documents.id")),
    )
    op.add_column("paper_analyses", sa.Column("document_text_hash", sa.Text()))
    op.add_column(
        "paper_analyses", sa.Column("source_coverage", JSONB(), nullable=False, server_default="{}")
    )
    op.add_column("paper_analyses", sa.Column("paper_type", sa.Text()))
    op.add_column(
        "paper_analyses",
        sa.Column("analyst_inferred_risks", ARRAY(sa.Text()), nullable=False, server_default="{}"),
    )
    op.create_check_constraint(
        "ck_paper_analyses_scope", "paper_analyses", "analysis_scope IN ('abstract_only','full_text')"
    )
    op.create_check_constraint(
        "ck_paper_analyses_scope_document_consistency",
        "paper_analyses",
        "(analysis_scope = 'full_text' AND paper_document_id IS NOT NULL "
        "AND document_text_hash IS NOT NULL) OR (analysis_scope = 'abstract_only' "
        "AND paper_document_id IS NULL AND document_text_hash IS NULL)",
    )
    op.create_check_constraint(
        "ck_paper_analyses_paper_type",
        "paper_analyses",
        "paper_type IS NULL OR paper_type IN "
        "('method','theoretical','empirical','survey','application','position','other')",
    )

    # ============ paper_analysis_evidence (§4.5) ============
    op.create_table(
        "paper_analysis_evidence",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_analysis_id", sa.BigInteger(), sa.ForeignKey("paper_analyses.id"), nullable=False),
        sa.Column("paper_document_id", sa.BigInteger(), sa.ForeignKey("paper_documents.id"), nullable=False),
        sa.Column("field_path", sa.Text(), nullable=False),
        sa.Column("evidence_kind", sa.Text(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("section_title", sa.Text()),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("quote_sha256", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("page_number >= 1", name="ck_evidence_page_number_positive"),
        sa.CheckConstraint(
            "evidence_kind IN ('reported','synthesis_support','inference_support')",
            name="ck_evidence_kind",
        ),
        sa.UniqueConstraint(
            "paper_analysis_id",
            "field_path",
            "paper_document_id",
            "page_number",
            "quote_sha256",
            name="uq_paper_analysis_evidence_identity",
        ),
    )
    op.create_index(
        "ix_evidence_analysis_field", "paper_analysis_evidence", ["paper_analysis_id", "field_path"]
    )


def downgrade() -> None:
    op.drop_index("ix_evidence_analysis_field", table_name="paper_analysis_evidence")
    op.drop_table("paper_analysis_evidence")

    op.drop_constraint("ck_paper_analyses_paper_type", "paper_analyses", type_="check")
    op.drop_constraint("ck_paper_analyses_scope_document_consistency", "paper_analyses", type_="check")
    op.drop_constraint("ck_paper_analyses_scope", "paper_analyses", type_="check")
    op.drop_column("paper_analyses", "analyst_inferred_risks")
    op.drop_column("paper_analyses", "paper_type")
    op.drop_column("paper_analyses", "source_coverage")
    op.drop_column("paper_analyses", "document_text_hash")
    op.drop_column("paper_analyses", "paper_document_id")
    op.drop_column("paper_analyses", "analysis_scope")

    op.drop_table("paper_document_pages")

    op.drop_index("ix_fetch_attempts_paper_attempted", table_name="paper_document_fetch_attempts")
    op.drop_table("paper_document_fetch_attempts")

    op.drop_index("ix_paper_documents_paper_extraction_status", table_name="paper_documents")
    op.drop_index("ix_paper_documents_paper", table_name="paper_documents")
    op.drop_table("paper_documents")
