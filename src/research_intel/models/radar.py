"""Data model for the configurable research radar.

Digests describe author claims at the available input scope. Impact assessments
are tied explicitly to an immutable research-profile version.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from research_intel.models.base import Base
from research_intel.models.enums import (
    AnchorRole,
    Confidence,
    DigestScope,
    DigestStatus,
    FindingKind,
    IdeaFeedbackStatus,
    IdeaSeedStatus,
    IdeaSourceRole,
    PaperFeedbackStatus,
    ProfileRelevance,
    RecommendedAction,
)


def _values(enum_type: type[enum.StrEnum]) -> tuple[str, ...]:
    return tuple(item.value for item in enum_type)


class ResearchProfile(Base):
    __tablename__ = "research_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Path to the profile's known-reference manifest YAML (ARCHITECTURE.md
    # "Target operating loop"). Deliberately NOT part of ResearchProfileVersion
    # / profile_hash: it is operational config about where the known corpus
    # lives, not research content — changing it must not bump the profile
    # version or invalidate existing digests/assessments.
    reference_manifest_path: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ResearchProfileVersion(Base):
    __tablename__ = "research_profile_versions"
    __table_args__ = (
        UniqueConstraint("profile_id", "version", name="uq_profile_versions_number"),
        UniqueConstraint("profile_id", "profile_hash", name="uq_profile_versions_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("research_profiles.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_hash: Mapped[str] = mapped_column(Text, nullable=False)
    research_questions: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    problem_classes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    methods: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    domains: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    adjacent_domains: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    current_hypotheses: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    desired_capabilities: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    exclusions: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    practical_constraints: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ResearchProfileAnchorPaper(Base):
    __tablename__ = "research_profile_anchor_papers"
    __table_args__ = (
        CheckConstraint(f"role IN {_values(AnchorRole)}", name="ck_profile_anchors_role"),
    )

    profile_version_id: Mapped[int] = mapped_column(
        ForeignKey("research_profile_versions.id"), primary_key=True
    )
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    role: Mapped[str] = mapped_column(Text, primary_key=True)
    note: Mapped[str | None] = mapped_column(Text)


class ProfileReferencePaper(Base):
    """A paper the user already knows for this research line (BACKLOG.md P0
    "Known reference corpus"). Deliberately role-free set membership — no
    detailed anchor taxonomy — and scoped to the PROFILE, not one version, so
    editing research questions never reclassifies already-known papers.
    Membership excludes a paper from the run report; it does not skip
    analysis (findings are still needed for idea generation)."""

    __tablename__ = "profile_reference_papers"

    profile_id: Mapped[int] = mapped_column(ForeignKey("research_profiles.id"), primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ProfileCheckpoint(Base):
    """The last successful `run` for a profile (BACKLOG.md P0 "Incremental
    discovery"). One row per profile; advanced only after a run completes
    without error so a failed or budget-exhausted run leaves the previous
    checkpoint intact and safely retryable."""

    __tablename__ = "profile_checkpoints"

    profile_id: Mapped[int] = mapped_column(ForeignKey("research_profiles.id"), primary_key=True)
    last_success_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))


class PaperFeedback(Base):
    """A user's decision about one paper for one research profile.

    Stored separately from papers and model assessments so feedback remains
    profile-specific and never rewrites historical model output.
    """

    __tablename__ = "paper_feedback"
    __table_args__ = (
        CheckConstraint(
            f"status IN {_values(PaperFeedbackStatus)}", name="ck_paper_feedback_status"
        ),
    )

    profile_id: Mapped[int] = mapped_column(
        ForeignKey("research_profiles.id"), primary_key=True
    )
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class IdeaFeedback(Base):
    """A user's decision about an idea seed, scoped to its research profile."""

    __tablename__ = "idea_feedback"
    __table_args__ = (
        CheckConstraint(
            f"status IN {_values(IdeaFeedbackStatus)}", name="ck_idea_feedback_status"
        ),
    )

    profile_id: Mapped[int] = mapped_column(
        ForeignKey("research_profiles.id"), primary_key=True
    )
    idea_seed_id: Mapped[int] = mapped_column(ForeignKey("idea_seeds.id"), primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PaperDigest(Base):
    __tablename__ = "paper_digests"
    __table_args__ = (
        UniqueConstraint(
            "paper_id", "input_hash", "input_scope", "prompt_hash", name="uq_paper_digests_identity"
        ),
        CheckConstraint(f"input_scope IN {_values(DigestScope)}", name="ck_paper_digests_scope"),
        CheckConstraint(f"status IN {_values(DigestStatus)}", name="ck_paper_digests_status"),
        CheckConstraint(f"confidence IN {_values(Confidence)}", name="ck_paper_digests_confidence"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    input_scope: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    problem: Mapped[str | None] = mapped_column(Text)
    proposed_approach: Mapped[str | None] = mapped_column(Text)
    core_mechanism: Mapped[str | None] = mapped_column(Text)
    main_claims: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    methods_or_objects: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    application_domains: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    uncertainties: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_id: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(Text, nullable=False)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaperProfileAssessment(Base):
    __tablename__ = "paper_profile_assessments"
    __table_args__ = (
        UniqueConstraint(
            "paper_digest_id", "profile_version_id", "prompt_hash", name="uq_profile_assessments_identity"
        ),
        CheckConstraint(
            f"relevance IN {_values(ProfileRelevance)}", name="ck_profile_assessments_relevance"
        ),
        CheckConstraint(
            f"recommended_action IN {_values(RecommendedAction)}",
            name="ck_profile_assessments_action",
        ),
        CheckConstraint(f"confidence IN {_values(Confidence)}", name="ck_profile_assessments_confidence"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    paper_digest_id: Mapped[int] = mapped_column(ForeignKey("paper_digests.id"), nullable=False)
    profile_version_id: Mapped[int] = mapped_column(
        ForeignKey("research_profile_versions.id"), nullable=False
    )
    relevance: Mapped[str] = mapped_column(Text, nullable=False)
    impact_types: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    why_it_matters: Mapped[str] = mapped_column(Text, nullable=False)
    connections: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    usable_elements: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    idea_hooks: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_id: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(Text, nullable=False)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Finding(Base):
    __tablename__ = "findings"
    __table_args__ = (
        CheckConstraint(f"kind IN {_values(FindingKind)}", name="ck_findings_kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id"), nullable=False)
    paper_digest_id: Mapped[int] = mapped_column(ForeignKey("paper_digests.id"), nullable=False)
    paper_profile_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_profile_assessments.id")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    source_field: Mapped[str] = mapped_column(Text, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IdeaSeed(Base):
    __tablename__ = "idea_seeds"
    __table_args__ = (
        UniqueConstraint(
            "profile_version_id", "input_hash", "prompt_hash", "title", name="uq_idea_seeds_identity"
        ),
        CheckConstraint(f"status IN {_values(IdeaSeedStatus)}", name="ck_idea_seeds_status"),
        CheckConstraint(f"confidence IN {_values(Confidence)}", name="ck_idea_seeds_confidence"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_version_id: Mapped[int] = mapped_column(
        ForeignKey("research_profile_versions.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default=IdeaSeedStatus.PROPOSED.value)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    research_question: Mapped[str] = mapped_column(Text, nullable=False)
    mechanism: Mapped[str] = mapped_column(Text, nullable=False)
    why_it_might_work: Mapped[str] = mapped_column(Text, nullable=False)
    first_test: Mapped[str] = mapped_column(Text, nullable=False)
    main_uncertainty: Mapped[str] = mapped_column(Text, nullable=False)
    expected_value: Mapped[str] = mapped_column(Text, nullable=False)
    source_summary: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_id: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(Text, nullable=False)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IdeaSeedSource(Base):
    __tablename__ = "idea_seed_sources"
    __table_args__ = (
        UniqueConstraint("idea_seed_id", "finding_id", name="uq_idea_seed_sources_finding"),
        CheckConstraint(f"role IN {_values(IdeaSourceRole)}", name="ck_idea_seed_sources_role"),
    )

    idea_seed_id: Mapped[int] = mapped_column(ForeignKey("idea_seeds.id"), primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("findings.id"), primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
