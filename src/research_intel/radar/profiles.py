from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from research_intel.models.enums import AnchorRole
from research_intel.models.paper import Paper, PaperSource
from research_intel.models.radar import (
    ResearchProfile,
    ResearchProfileAnchorPaper,
    ResearchProfileVersion,
)

_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
AnchorRoleValue = Literal["foundational", "current_work", "positive_example", "negative_example"]


class ProfileAnchor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: AnchorRoleValue
    note: str | None = None
    paper_id: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    openalex_id: str | None = None

    @model_validator(mode="after")
    def _exactly_one_identifier(self) -> ProfileAnchor:
        identifiers = [self.paper_id, self.doi, self.arxiv_id, self.openalex_id]
        if sum(value is not None for value in identifiers) != 1:
            raise ValueError("an anchor must provide exactly one of paper_id, doi, arxiv_id, openalex_id")
        return self


class ResearchProfileDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str
    description: str
    research_questions: list[str] = Field(default_factory=list)
    problem_classes: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    adjacent_domains: list[str] = Field(default_factory=list)
    current_hypotheses: list[str] = Field(default_factory=list)
    desired_capabilities: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    practical_constraints: list[str] = Field(default_factory=list)
    anchors: list[ProfileAnchor] = Field(default_factory=list)
    # Path to a manifest of papers the user already knows for this line
    # (BACKLOG.md P0). Optional: a profile may start from zero. Deliberately
    # excluded from content_hash() — it is where the known corpus lives, not
    # research content, so pointing it elsewhere must not bump the profile
    # version or invalidate existing digests/assessments.
    reference_manifest: str | None = None

    @field_validator("reference_manifest")
    @classmethod
    def _manifest_path_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str) -> str:
        value = value.strip().lower()
        if not _SLUG.fullmatch(value):
            raise ValueError("slug must contain lowercase letters, digits, and single hyphens")
        return value

    @field_validator("name", "description")
    @classmethod
    def _required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator(
        "research_questions",
        "problem_classes",
        "methods",
        "domains",
        "adjacent_domains",
        "current_hypotheses",
        "desired_capabilities",
        "keywords",
        "exclusions",
        "practical_constraints",
    )
    @classmethod
    def _clean_lists(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            value = raw.strip()
            key = value.casefold()
            if value and key not in seen:
                cleaned.append(value)
                seen.add(key)
        return cleaned

    @model_validator(mode="after")
    def _has_research_content(self) -> ResearchProfileDefinition:
        if not any(
            (
                self.research_questions,
                self.problem_classes,
                self.methods,
                self.domains,
                self.keywords,
            )
        ):
            raise ValueError(
                "profile needs at least one research question, problem class, method, domain, or keyword"
            )
        return self

    def content_hash(self) -> str:
        payload = self.model_dump(mode="json", exclude={"reference_manifest"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_profile(path: str | Path) -> ResearchProfileDefinition:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return ResearchProfileDefinition.model_validate(raw)


def _resolve_anchor(session: Session, anchor: ProfileAnchor) -> Paper:
    if anchor.paper_id is not None:
        paper = session.get(Paper, anchor.paper_id)
    elif anchor.doi is not None:
        paper = session.execute(select(Paper).where(func.lower(Paper.doi) == anchor.doi.lower())).scalars().first()
    elif anchor.arxiv_id is not None:
        paper = session.execute(
            select(Paper)
            .join(PaperSource, PaperSource.paper_id == Paper.id)
            .where(
                PaperSource.source == "arxiv",
                func.lower(PaperSource.source_native_id) == anchor.arxiv_id.lower(),
            )
        ).scalars().first()
    else:
        assert anchor.openalex_id is not None
        paper = session.execute(
            select(Paper)
            .join(PaperSource, PaperSource.paper_id == Paper.id)
            .where(
                PaperSource.source == "openalex",
                func.lower(PaperSource.source_native_id) == anchor.openalex_id.lower(),
            )
        ).scalars().first()
    if paper is None:
        raise ValueError(f"profile anchor does not resolve to a canonical paper: {anchor.model_dump()}")
    return paper


def current_profile_version(session: Session, slug: str) -> tuple[ResearchProfile, ResearchProfileVersion]:
    row = session.execute(
        select(ResearchProfile, ResearchProfileVersion)
        .join(ResearchProfileVersion, ResearchProfileVersion.profile_id == ResearchProfile.id)
        .where(ResearchProfile.slug == slug, ResearchProfile.is_active.is_(True))
        .order_by(ResearchProfileVersion.version.desc())
    ).first()
    if row is None:
        raise ValueError(f"unknown or inactive research profile: {slug}")
    return row[0], row[1]


def upsert_profile(
    session: Session, definition: ResearchProfileDefinition
) -> tuple[ResearchProfile, ResearchProfileVersion, bool]:
    profile_hash = definition.content_hash()
    profile = session.execute(
        select(ResearchProfile).where(ResearchProfile.slug == definition.slug)
    ).scalars().first()
    if profile is None:
        profile = ResearchProfile(
            slug=definition.slug,
            name=definition.name,
            description=definition.description,
            is_active=True,
            reference_manifest_path=definition.reference_manifest,
        )
        session.add(profile)
        session.flush()
        next_version = 1
    else:
        # reference_manifest is deliberately outside content_hash() (it's
        # operational config, not research content) — sync it unconditionally,
        # including on the unchanged-hash early return below, so re-pointing
        # it at a different manifest doesn't require an unrelated profile edit.
        profile.reference_manifest_path = definition.reference_manifest
        existing = session.execute(
            select(ResearchProfileVersion).where(
                ResearchProfileVersion.profile_id == profile.id,
                ResearchProfileVersion.profile_hash == profile_hash,
            )
        ).scalars().first()
        if existing is not None:
            return profile, existing, False
        latest = session.execute(
            select(func.max(ResearchProfileVersion.version)).where(
                ResearchProfileVersion.profile_id == profile.id
            )
        ).scalar_one()
        next_version = int(latest or 0) + 1
        profile.name = definition.name
        profile.description = definition.description
        profile.is_active = True
        profile.updated_at = datetime.now(UTC)

    version = ResearchProfileVersion(
        profile_id=profile.id,
        version=next_version,
        profile_hash=profile_hash,
        research_questions=definition.research_questions,
        problem_classes=definition.problem_classes,
        methods=definition.methods,
        domains=definition.domains,
        adjacent_domains=definition.adjacent_domains,
        current_hypotheses=definition.current_hypotheses,
        desired_capabilities=definition.desired_capabilities,
        keywords=definition.keywords,
        exclusions=definition.exclusions,
        practical_constraints=definition.practical_constraints,
    )
    session.add(version)
    session.flush()

    valid_roles = {item.value for item in AnchorRole}
    for anchor in definition.anchors:
        if anchor.role not in valid_roles:  # defensive; Pydantic already validates the literal
            raise ValueError(f"invalid anchor role: {anchor.role}")
        paper = _resolve_anchor(session, anchor)
        session.add(
            ResearchProfileAnchorPaper(
                profile_version_id=version.id,
                paper_id=paper.id,
                role=anchor.role,
                note=anchor.note.strip() if anchor.note else None,
            )
        )
    return profile, version, True


def profile_context(profile: ResearchProfile, version: ResearchProfileVersion) -> str:
    payload = {
        "name": profile.name,
        "description": profile.description,
        "research_questions": version.research_questions,
        "problem_classes": version.problem_classes,
        "methods": version.methods,
        "domains": version.domains,
        "adjacent_domains": version.adjacent_domains,
        "current_hypotheses": version.current_hypotheses,
        "desired_capabilities": version.desired_capabilities,
        "keywords": version.keywords,
        "exclusions": version.exclusions,
        "practical_constraints": version.practical_constraints,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
