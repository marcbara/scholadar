"""Phase 1 schema: relevance columns on papers, paper_analyses,
paper_analysis_attempts, paper_transfer_candidates, domain_objects,
domain_object_aliases, paper_domain_objects.

Mirrors PHASE1_PLAN.md §4 exactly (revision 2, reviewed, dependency-ordered).

Revision ID: 0002
Revises: 0001
Create Date: 2026-08-20

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ============ relevance filter columns on papers (§10) ============
    op.add_column("papers", sa.Column("relevance_tier", sa.Text()))
    op.add_column(
        "papers",
        sa.Column(
            "relevance_matched_keywords", ARRAY(sa.Text()), nullable=False, server_default="{}"
        ),
    )
    op.add_column("papers", sa.Column("relevance_config_hash", sa.Text()))
    op.add_column("papers", sa.Column("relevance_computed_at", sa.DateTime(timezone=True)))
    op.add_column(
        "papers", sa.Column("relevance_run_id", sa.BigInteger(), sa.ForeignKey("runs.id"))
    )
    op.create_check_constraint(
        "ck_papers_relevance_tier",
        "papers",
        "relevance_tier IS NULL OR relevance_tier IN ('core','irrelevant')",
    )

    # ============ paper analyses (spec §5.2) ============
    op.create_table(
        "paper_analyses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("analysis_input_hash", sa.Text(), nullable=False),
        sa.Column("one_sentence_problem", sa.Text(), nullable=False),
        sa.Column("one_sentence_contribution", sa.Text(), nullable=False),
        sa.Column("problem_class", sa.Text()),
        sa.Column("method_family", sa.Text()),
        sa.Column("mathematical_or_algorithmic_difference", sa.Text(), nullable=False),
        sa.Column("depends_on_prior_result", sa.Text()),
        sa.Column("assumptions", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("theoretical_results", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("empirical_results", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("baseline_actually_beaten", sa.Text()),
        sa.Column("datasets", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("benchmarks", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("limitations", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("explicit_no_limitations_found", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("stated_future_work", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("claimed_novelty", sa.Text()),
        sa.Column("actual_novelty_summary", sa.Text(), nullable=False),
        sa.Column("failure_conditions", sa.Text()),
        sa.Column("contradictions_or_tensions", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("not_extractable_fields", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("passed_gate_b", sa.Boolean(), nullable=False),
        sa.Column("gate_b_failure_reasons", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("gate_b_hard_fail", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("regenerated_after_gate_b_failure", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("llm_call_id", sa.BigInteger(), sa.ForeignKey("llm_calls.id")),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("generated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("confidence IN ('low','medium','high')", name="ck_paper_analyses_confidence"),
    )
    op.create_index("ix_paper_analyses_paper", "paper_analyses", ["paper_id"])
    # Partial unique index (review fix #1/#6): at most one PASSING analysis
    # per (paper, exact prompt content, exact input content). Failed/retried
    # attempts are NOT covered — see paper_analysis_attempts for full history.
    op.create_index(
        "ux_paper_analyses_current_pass",
        "paper_analyses",
        ["paper_id", "prompt_hash", "analysis_input_hash"],
        unique=True,
        postgresql_where=sa.text("passed_gate_b = true"),
    )

    # ============ per-attempt audit (review fix #4) ============
    op.create_table(
        "paper_analysis_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_analysis_id", sa.BigInteger(), sa.ForeignKey("paper_analyses.id"), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("llm_call_id", sa.BigInteger(), sa.ForeignKey("llm_calls.id")),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("passed_gate_b", sa.Boolean(), nullable=False),
        sa.Column("gate_b_failure_reasons", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("paper_analysis_id", "attempt_number", name="uq_paper_analysis_attempt_number"),
    )

    # ============ transfer candidates (review fix #2) ============
    op.create_table(
        "paper_transfer_candidates",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_analysis_id", sa.BigInteger(), sa.ForeignKey("paper_analyses.id"), nullable=False),
        sa.Column("object_mention", sa.Text(), nullable=False),
        sa.Column("target_domain", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_paper_transfer_candidates_analysis", "paper_transfer_candidates", ["paper_analysis_id"]
    )

    # ============ domain objects (spec §5.4), review fix #3 ============
    op.create_table(
        "domain_objects",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("canonical_name", sa.Text(), nullable=False),
        sa.Column("domain", sa.Text()),
        sa.Column("object_type", sa.Text()),
        sa.Column("definition", sa.Text()),
        sa.Column("mathematical_structure", sa.Text()),
        sa.Column("assumptions", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("typical_problems_solved", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("known_applications", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("needs_human_review", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("review_reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ux_domain_objects_canonical_name",
        "domain_objects",
        [sa.text("lower(canonical_name)")],
        unique=True,
    )

    # Review fix #6: replaces the invalid `aliases TEXT[]` +
    # `ANY(lower(aliases))` construct with a proper table. Deliberately NOT
    # unique on alias_normalized — an alias CAN legitimately point at more
    # than one object (homonymous terms); object_extractor.py treats >1
    # match as ambiguous and never auto-merges.
    op.create_table(
        "domain_object_aliases",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("domain_object_id", sa.BigInteger(), sa.ForeignKey("domain_objects.id"), nullable=False),
        sa.Column("alias", sa.Text(), nullable=False),
        sa.Column("alias_normalized", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_domain_object_aliases_normalized", "domain_object_aliases", ["alias_normalized"]
    )

    # ============ paper <-> domain object link (spec §5.4 source_papers) ============
    op.create_table(
        "paper_domain_objects",
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("domain_object_id", sa.BigInteger(), sa.ForeignKey("domain_objects.id"), primary_key=True),
        sa.Column(
            "paper_analysis_id", sa.BigInteger(), sa.ForeignKey("paper_analyses.id"), primary_key=True
        ),
        sa.Column("mention_context", sa.Text()),
        sa.Column("raw_candidate", JSONB()),
        sa.Column("matched_via", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "matched_via IN ('canonical_name','alias','created_new')",
            name="ck_paper_domain_objects_matched_via",
        ),
    )


def downgrade() -> None:
    op.drop_table("paper_domain_objects")
    op.drop_table("domain_object_aliases")
    op.drop_index("ux_domain_objects_canonical_name", table_name="domain_objects")
    op.drop_table("domain_objects")
    op.drop_table("paper_transfer_candidates")
    op.drop_table("paper_analysis_attempts")
    op.drop_index("ux_paper_analyses_current_pass", table_name="paper_analyses")
    op.drop_table("paper_analyses")
    op.drop_constraint("ck_papers_relevance_tier", "papers", type_="check")
    op.drop_column("papers", "relevance_run_id")
    op.drop_column("papers", "relevance_computed_at")
    op.drop_column("papers", "relevance_config_hash")
    op.drop_column("papers", "relevance_matched_keywords")
    op.drop_column("papers", "relevance_tier")
