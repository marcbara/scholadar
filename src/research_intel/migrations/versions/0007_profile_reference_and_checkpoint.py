"""Profile reference-paper membership and per-profile run checkpoints.

Revision ID: 0007
Revises: 0006
Create Date: 2026-08-24

Supports BACKLOG.md P0 (`research-intel run --profile <slug>`): a
role-free "known reference corpus" per profile and the last-successful-run
checkpoint that makes discovery incremental.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("research_profiles", sa.Column("reference_manifest_path", sa.Text()))

    op.create_table(
        "profile_reference_papers",
        sa.Column("profile_id", sa.BigInteger(), sa.ForeignKey("research_profiles.id"), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "profile_checkpoints",
        sa.Column("profile_id", sa.BigInteger(), sa.ForeignKey("research_profiles.id"), primary_key=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
    )


def downgrade() -> None:
    op.drop_table("profile_checkpoints")
    op.drop_table("profile_reference_papers")
    op.drop_column("research_profiles", "reference_manifest_path")
