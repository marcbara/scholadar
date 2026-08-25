"""Evidence-first pipeline: paper_evidence_candidates.

The vertical slice (PHASE1_FULLTEXT_VERTICAL5_RESULT.md) found that asking
one model call to comprehend 24-41 pages, synthesize an analysis, track
exact physical page numbers, AND copy dozens of verbatim quotes is
unreliable — not a prompt-tuning problem. Redesigned as two stages: a cheap
model extracts literal quote candidates per page, each immediately verified
against paper_document_pages and persisted here with a stable id; a strong
model then synthesizes the analysis referencing only these pre-verified
ids, never producing new quotes. paper_analysis_evidence (0003) is
unchanged in shape — it still stores the final (page, quote) pair, just
resolved from a catalog id at synthesis time instead of re-verified from a
model-produced quote.

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-21

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paper_evidence_candidates",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_document_id", sa.BigInteger(), sa.ForeignKey("paper_documents.id"), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("quote_sha256", sa.Text(), nullable=False),
        sa.Column("potentially_supports", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "paper_document_id", "page_number", "quote_sha256", name="uq_evidence_candidates_identity"
        ),
        sa.CheckConstraint("page_number >= 1", name="ck_evidence_candidates_page_number_positive"),
    )
    op.create_index(
        "ix_evidence_candidates_document", "paper_evidence_candidates", ["paper_document_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_evidence_candidates_document", table_name="paper_evidence_candidates")
    op.drop_table("paper_evidence_candidates")
