"""Configurable research radar schema.

Revision ID: 0006
Revises: 0005
Create Date: 2026-08-20

The Phase 1 verifier tables created by 0002-0005 are retained as historical
audit data. Active radar services write only the tables introduced here.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_profiles",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("slug", name="uq_research_profiles_slug"),
    )

    op.create_table(
        "research_profile_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("profile_id", sa.BigInteger(), sa.ForeignKey("research_profiles.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("profile_hash", sa.Text(), nullable=False),
        sa.Column("research_questions", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("problem_classes", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("methods", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("domains", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("adjacent_domains", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("current_hypotheses", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("desired_capabilities", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("keywords", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("exclusions", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("practical_constraints", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("profile_id", "version", name="uq_profile_versions_number"),
        sa.UniqueConstraint("profile_id", "profile_hash", name="uq_profile_versions_hash"),
    )

    op.create_table(
        "research_profile_anchor_papers",
        sa.Column(
            "profile_version_id",
            sa.BigInteger(),
            sa.ForeignKey("research_profile_versions.id"),
            primary_key=True,
        ),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), primary_key=True),
        sa.Column("role", sa.Text(), primary_key=True),
        sa.Column("note", sa.Text()),
        sa.CheckConstraint(
            "role IN ('foundational','current_work','positive_example','negative_example')",
            name="ck_profile_anchors_role",
        ),
    )

    op.create_table(
        "paper_digests",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("input_scope", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text()),
        sa.Column("proposed_approach", sa.Text()),
        sa.Column("core_mechanism", sa.Text()),
        sa.Column("main_claims", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("methods_or_objects", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("application_domains", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("uncertainties", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("model", sa.Text()),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("llm_call_id", sa.BigInteger(), sa.ForeignKey("llm_calls.id")),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "paper_id", "input_hash", "input_scope", "prompt_hash", name="uq_paper_digests_identity"
        ),
        sa.CheckConstraint(
            "input_scope IN ('metadata_abstract','full_text')", name="ck_paper_digests_scope"
        ),
        sa.CheckConstraint(
            "status IN ('ready','partial','insufficient_input')", name="ck_paper_digests_status"
        ),
        sa.CheckConstraint("confidence IN ('low','medium','high')", name="ck_paper_digests_confidence"),
    )
    op.create_index("ix_paper_digests_paper_generated", "paper_digests", ["paper_id", "generated_at"])

    op.create_table(
        "paper_profile_assessments",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("paper_digest_id", sa.BigInteger(), sa.ForeignKey("paper_digests.id"), nullable=False),
        sa.Column(
            "profile_version_id",
            sa.BigInteger(),
            sa.ForeignKey("research_profile_versions.id"),
            nullable=False,
        ),
        sa.Column("relevance", sa.Text(), nullable=False),
        sa.Column("impact_types", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("why_it_matters", sa.Text(), nullable=False),
        sa.Column("connections", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("usable_elements", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("idea_hooks", ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("recommended_action", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("llm_call_id", sa.BigInteger(), sa.ForeignKey("llm_calls.id")),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "paper_digest_id", "profile_version_id", "prompt_hash", name="uq_profile_assessments_identity"
        ),
        sa.CheckConstraint(
            "relevance IN ('direct','adjacent','weak','irrelevant')",
            name="ck_profile_assessments_relevance",
        ),
        sa.CheckConstraint(
            "recommended_action IN ('ignore','watch','read','use','investigate_now')",
            name="ck_profile_assessments_action",
        ),
        sa.CheckConstraint(
            "confidence IN ('low','medium','high')", name="ck_profile_assessments_confidence"
        ),
        sa.CheckConstraint(
            "impact_types <@ ARRAY['method','problem','evidence','capability',"
            "'threat','opportunity','context']::text[]",
            name="ck_profile_assessments_impact_types",
        ),
    )
    op.create_index(
        "ix_profile_assessments_profile_relevance",
        "paper_profile_assessments",
        ["profile_version_id", "relevance", "generated_at"],
    )

    op.create_table(
        "findings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("paper_id", sa.BigInteger(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("paper_digest_id", sa.BigInteger(), sa.ForeignKey("paper_digests.id"), nullable=False),
        sa.Column(
            "paper_profile_assessment_id",
            sa.BigInteger(),
            sa.ForeignKey("paper_profile_assessments.id"),
        ),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("source_field", sa.Text(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "kind IN ('problem','approach','mechanism','claim','method_object',"
            "'application','uncertainty','idea_hook')",
            name="ck_findings_kind",
        ),
    )
    op.create_index(
        "uq_findings_digest_global",
        "findings",
        ["paper_digest_id", "kind", "source_field", "ordinal"],
        unique=True,
        postgresql_where=sa.text("paper_profile_assessment_id IS NULL"),
    )
    op.create_index(
        "uq_findings_assessment",
        "findings",
        ["paper_profile_assessment_id", "kind", "source_field", "ordinal"],
        unique=True,
        postgresql_where=sa.text("paper_profile_assessment_id IS NOT NULL"),
    )

    op.create_table(
        "idea_seeds",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "profile_version_id",
            sa.BigInteger(),
            sa.ForeignKey("research_profile_versions.id"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default="proposed"),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("research_question", sa.Text(), nullable=False),
        sa.Column("mechanism", sa.Text(), nullable=False),
        sa.Column("why_it_might_work", sa.Text(), nullable=False),
        sa.Column("first_test", sa.Text(), nullable=False),
        sa.Column("main_uncertainty", sa.Text(), nullable=False),
        sa.Column("expected_value", sa.Text(), nullable=False),
        sa.Column("source_summary", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("llm_call_id", sa.BigInteger(), sa.ForeignKey("llm_calls.id")),
        sa.Column("run_id", sa.BigInteger(), sa.ForeignKey("runs.id")),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "profile_version_id", "input_hash", "prompt_hash", "title", name="uq_idea_seeds_identity"
        ),
        sa.CheckConstraint(
            "status IN ('proposed','watch','pursue','dismissed')", name="ck_idea_seeds_status"
        ),
        sa.CheckConstraint("confidence IN ('low','medium','high')", name="ck_idea_seeds_confidence"),
    )

    op.create_table(
        "idea_seed_sources",
        sa.Column("idea_seed_id", sa.BigInteger(), sa.ForeignKey("idea_seeds.id"), primary_key=True),
        sa.Column("finding_id", sa.BigInteger(), sa.ForeignKey("findings.id"), primary_key=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.UniqueConstraint("idea_seed_id", "finding_id", name="uq_idea_seed_sources_finding"),
        sa.CheckConstraint(
            "role IN ('problem','method','evidence','inspiration','tension')",
            name="ck_idea_seed_sources_role",
        ),
    )


def downgrade() -> None:
    op.drop_table("idea_seed_sources")
    op.drop_table("idea_seeds")
    op.drop_index("uq_findings_assessment", table_name="findings")
    op.drop_index("uq_findings_digest_global", table_name="findings")
    op.drop_table("findings")
    op.drop_index("ix_profile_assessments_profile_relevance", table_name="paper_profile_assessments")
    op.drop_table("paper_profile_assessments")
    op.drop_index("ix_paper_digests_paper_generated", table_name="paper_digests")
    op.drop_table("paper_digests")
    op.drop_table("research_profile_anchor_papers")
    op.drop_table("research_profile_versions")
    op.drop_table("research_profiles")
