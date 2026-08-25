"""Relax paper_analyses.mathematical_or_algorithmic_difference to nullable.

Discovered running the real full-text vertical slice
(PHASE1_FULLTEXT_RECOVERY_PLAN.md §13): the full-text schema (§8.2)
correctly allows this field to be null for papers where it legitimately
doesn't apply (e.g. surveys), matching analysis/fulltext_schema.py and
analysis/evidence.py's already-conditional handling — but the original
migration 0002 declared the column NOT NULL, inherited unmodified from the
abstract-only schema where the field is always required. The abstract-only
Python path (analysis/schema.py) still always supplies a non-null value, so
this only relaxes what the DB will accept, not what either path produces.

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-21

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "paper_analyses", "mathematical_or_algorithmic_difference", existing_type=sa.Text(), nullable=True
    )


def downgrade() -> None:
    op.alter_column(
        "paper_analyses", "mathematical_or_algorithmic_difference", existing_type=sa.Text(), nullable=False
    )
