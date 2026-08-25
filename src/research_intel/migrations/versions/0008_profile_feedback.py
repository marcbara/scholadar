"""Profile-scoped paper and idea feedback.

Revision ID: 0008
Revises: 0007
Create Date: 2026-08-25

Keeps user decisions separate from canonical papers and append-only model
output while allowing resolved attention items to stay resolved.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paper_feedback",
        sa.Column("profile_id", sa.BigInteger(), sa.ForeignKey("research_profiles.id"), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('seen', 'worth_reading', 'useful', 'irrelevant')",
            name="ck_paper_feedback_status",
        ),
    )

    op.create_table(
        "idea_feedback",
        sa.Column("profile_id", sa.BigInteger(), sa.ForeignKey("research_profiles.id"), primary_key=True),
        sa.Column("idea_seed_id", sa.BigInteger(), sa.ForeignKey("idea_seeds.id"), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('pursued', 'parked', 'dismissed')",
            name="ck_idea_feedback_status",
        ),
    )


def downgrade() -> None:
    op.drop_table("idea_feedback")
    op.drop_table("paper_feedback")
