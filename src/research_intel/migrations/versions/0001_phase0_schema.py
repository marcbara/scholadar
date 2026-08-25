"""Phase 0 schema: runs, papers, source_records, normalization_attempts,
paper_sources, duplicate_candidates, authors, paper_authors, citations,
paper_topics, llm_calls.

Mirrors PHASE0_PLAN.md §4 exactly (revision 3, dependency-ordered, reviewed).

Revision ID: 0001
Revises:
Create Date: 2026-08-19

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # ============ operational root ============
    op.create_table(
        "runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.Text(), nullable=False, server_default="running"),
        sa.Column("config_hash", sa.Text(), nullable=False),
        sa.Column("stats", JSONB(), nullable=False, server_default="{}"),
        sa.Column("error", sa.Text()),
        sa.CheckConstraint(
            "status IN ('running','completed','incomplete','failed')", name="ck_runs_status"
        ),
    )

    # ============ canonical root ============
    op.create_table(
        "papers",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("abstract", sa.Text()),
        sa.Column("publication_date", sa.Date()),
        sa.Column("first_seen_date", sa.Date(), server_default=sa.func.current_date(), nullable=False),
        sa.Column("venue", sa.Text()),
        sa.Column("doi", sa.Text()),
        sa.Column("arxiv_id", sa.Text()),
        sa.Column("openalex_id", sa.Text()),
        sa.Column("cited_by_count", sa.Integer()),
        sa.Column("is_duplicate_of", sa.BigInteger(), sa.ForeignKey("papers.id")),
        sa.Column("ingestion_status", sa.Text(), nullable=False, server_default="ingested"),
        sa.Column("full_text_available", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "ingestion_status IN ('ingested','normalized','analyzed','failed')",
            name="ck_papers_ingestion_status",
        ),
    )
    op.create_index(
        "ux_papers_doi", "papers", ["doi"], unique=True,
        postgresql_where=sa.text("doi IS NOT NULL AND is_duplicate_of IS NULL"),
    )
    op.create_index(
        "ux_papers_arxiv", "papers", ["arxiv_id"], unique=True,
        postgresql_where=sa.text("arxiv_id IS NOT NULL AND is_duplicate_of IS NULL"),
    )
    op.create_index(
        "ux_papers_openalex", "papers", ["openalex_id"], unique=True,
        postgresql_where=sa.text("openalex_id IS NOT NULL"),
    )

    # ============ raw ingestion staging ============
    op.create_table(
        "source_records",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_native_id", sa.Text(), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_metadata", JSONB(), nullable=False),
        sa.Column("metadata_hash", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Text()),
        sa.Column("normalization_status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("normalization_error", sa.Text()),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "source", "source_native_id", "metadata_hash", name="uq_source_records_revision"
        ),
        sa.UniqueConstraint(
            "id", "source", "source_native_id", name="uq_source_records_id_source_native"
        ),
        sa.CheckConstraint(
            "normalization_status IN ('pending','normalized','failed')",
            name="ck_source_records_status",
        ),
    )
    op.create_index(
        "ix_source_records_pending", "source_records", ["normalization_status"],
        postgresql_where=sa.text("normalization_status IN ('pending','failed')"),
    )

    op.create_table(
        "normalization_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("source_record_id", sa.BigInteger(), sa.ForeignKey("source_records.id"), nullable=False),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("attempted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.CheckConstraint("status IN ('normalized','failed')", name="ck_norm_attempts_status"),
    )
    op.create_index("ix_norm_attempts_record", "normalization_attempts", ["source_record_id"])

    # ============ bibliographic backbone ============
    op.create_table(
        "paper_sources",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_native_id", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text()),
        sa.Column("latest_record_id", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("source", "source_native_id", name="uq_paper_sources_source_native"),
        sa.ForeignKeyConstraint(
            ["latest_record_id", "source", "source_native_id"],
            ["source_records.id", "source_records.source", "source_records.source_native_id"],
            name="fk_paper_sources_latest_record",
        ),
    )

    op.create_table(
        "duplicate_candidates",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_a_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("paper_b_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("match_method", sa.Text(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("evidence", JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("decided_by", sa.Text()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "paper_a_id", "paper_b_id", "match_method", name="uq_dup_candidate_pair_method"
        ),
        sa.CheckConstraint("paper_a_id < paper_b_id", name="ck_dup_candidate_ordered_pair"),
        sa.CheckConstraint(
            "status IN ('open','confirmed','rejected')", name="ck_dup_candidate_status"
        ),
    )

    op.create_table(
        "authors",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("openalex_id", sa.Text(), unique=True),
        sa.Column("orcid", sa.Text()),
    )

    op.create_table(
        "paper_authors",
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("author_id", sa.BigInteger(), sa.ForeignKey("authors.id"), primary_key=True),
        sa.Column("author_position", sa.Integer()),
    )

    op.create_table(
        "citations",
        sa.Column("citing_paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("cited_openalex_id", sa.Text(), primary_key=True),
        sa.Column("cited_paper_id", sa.BigInteger(), sa.ForeignKey("papers.id")),
    )

    op.create_table(
        "paper_topics",
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("topic", sa.Text(), primary_key=True),
        sa.Column("source", sa.Text(), primary_key=True),
        sa.Column("score", sa.Float()),
    )

    # ============ operational substrate ============
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("temperature", sa.Float()),
        sa.Column("max_tokens", sa.Integer()),
        sa.Column("request_body", JSONB(), nullable=False),
        sa.Column("response_body", JSONB()),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("cost_eur", sa.Numeric(10, 6)),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('ok','schema_invalid','repaired','failed','cache_hit')",
            name="ck_llm_calls_status",
        ),
    )
    op.create_index(
        "ix_llm_calls_cache", "llm_calls", ["cache_key"],
        postgresql_where=sa.text("status IN ('ok','repaired')"),
    )


def downgrade() -> None:
    op.drop_table("llm_calls")
    op.drop_table("paper_topics")
    op.drop_table("citations")
    op.drop_table("paper_authors")
    op.drop_table("authors")
    op.drop_table("duplicate_candidates")
    op.drop_table("paper_sources")
    op.drop_table("normalization_attempts")
    op.drop_table("source_records")
    op.drop_index("ux_papers_openalex", table_name="papers")
    op.drop_index("ux_papers_arxiv", table_name="papers")
    op.drop_index("ux_papers_doi", table_name="papers")
    op.drop_table("papers")
    op.drop_table("runs")
