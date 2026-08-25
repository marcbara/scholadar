from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.config import RadarConfig
from research_intel.llm.base import LLMProvider, LLMRequest
from research_intel.llm.prompts import load_prompt
from research_intel.models.enums import DigestScope, DigestStatus, FindingKind
from research_intel.models.llm_call import LLMCall
from research_intel.models.paper import Paper, PaperTopic
from research_intel.models.radar import (
    Finding,
    PaperDigest,
    PaperProfileAssessment,
    ResearchProfile,
    ResearchProfileVersion,
)
from research_intel.radar.profiles import profile_context
from research_intel.radar.schemas import PaperDigestOutput, PaperImpactOutput


@dataclass(frozen=True)
class RadarPaperOutcome:
    paper_id: int
    digest_id: int
    assessment_id: int | None
    digest_status: str
    relevance: str | None
    digest_created: bool
    assessment_created: bool


def paper_input_payload(session: Session, paper: Paper) -> dict[str, object]:
    topics = list(
        session.execute(
            select(PaperTopic.topic)
            .where(PaperTopic.paper_id == paper.id)
            .order_by(PaperTopic.topic)
        ).scalars()
    )
    return {
        "title": paper.title.strip(),
        "abstract": paper.abstract.strip() if paper.abstract and paper.abstract.strip() else None,
        "publication_date": paper.publication_date.isoformat() if paper.publication_date else None,
        "venue": paper.venue.strip() if paper.venue and paper.venue.strip() else None,
        "topics": topics,
    }


def content_hash(payload: object) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _recent_llm_call_id(session: Session, prompt_hash: str, run_id: int | None) -> int | None:
    row = session.execute(
        select(LLMCall)
        .where(LLMCall.prompt_hash == prompt_hash, LLMCall.run_id == run_id)
        .order_by(LLMCall.created_at.desc(), LLMCall.id.desc())
    ).scalars().first()
    return row.id if row is not None else None


def _digest_status(output: PaperDigestOutput) -> str:
    if output.problem and output.proposed_approach:
        return DigestStatus.READY.value
    return DigestStatus.PARTIAL.value


def _add_finding(
    session: Session,
    *,
    digest: PaperDigest,
    assessment: PaperProfileAssessment | None,
    kind: str,
    source_field: str,
    ordinal: int,
    statement: str,
) -> None:
    conditions = [
        Finding.paper_digest_id == digest.id,
        Finding.kind == kind,
        Finding.source_field == source_field,
        Finding.ordinal == ordinal,
    ]
    if assessment is None:
        conditions.append(Finding.paper_profile_assessment_id.is_(None))
    else:
        conditions.append(Finding.paper_profile_assessment_id == assessment.id)
    if session.execute(select(Finding.id).where(*conditions)).scalar_one_or_none() is None:
        session.add(
            Finding(
                paper_id=digest.paper_id,
                paper_digest_id=digest.id,
                paper_profile_assessment_id=assessment.id if assessment else None,
                kind=kind,
                statement=statement,
                source_field=source_field,
                ordinal=ordinal,
            )
        )


def materialize_findings(
    session: Session, digest: PaperDigest, assessment: PaperProfileAssessment | None
) -> None:
    scalar_fields = (
        ("problem", FindingKind.PROBLEM.value),
        ("proposed_approach", FindingKind.APPROACH.value),
        ("core_mechanism", FindingKind.MECHANISM.value),
    )
    for field_name, kind in scalar_fields:
        value = getattr(digest, field_name)
        if value:
            _add_finding(
                session,
                digest=digest,
                assessment=None,
                kind=kind,
                source_field=field_name,
                ordinal=0,
                statement=value,
            )

    list_fields = (
        ("main_claims", FindingKind.CLAIM.value),
        ("methods_or_objects", FindingKind.METHOD_OBJECT.value),
        ("application_domains", FindingKind.APPLICATION.value),
        ("uncertainties", FindingKind.UNCERTAINTY.value),
    )
    for field_name, kind in list_fields:
        for ordinal, value in enumerate(getattr(digest, field_name)):
            _add_finding(
                session,
                digest=digest,
                assessment=None,
                kind=kind,
                source_field=field_name,
                ordinal=ordinal,
                statement=value,
            )

    if assessment is not None:
        for ordinal, value in enumerate(assessment.usable_elements):
            _add_finding(
                session,
                digest=digest,
                assessment=assessment,
                kind=FindingKind.METHOD_OBJECT.value,
                source_field="usable_elements",
                ordinal=ordinal,
                statement=value,
            )
        for ordinal, value in enumerate(assessment.idea_hooks):
            _add_finding(
                session,
                digest=digest,
                assessment=assessment,
                kind=FindingKind.IDEA_HOOK.value,
                source_field="idea_hooks",
                ordinal=ordinal,
                statement=value,
            )


async def digest_paper(
    session: Session,
    provider: LLMProvider,
    model: str,
    paper: Paper,
    run_id: int | None,
    prompts_dir: str | Path | Traversable,
    radar_config: RadarConfig,
) -> tuple[PaperDigest, bool]:
    template = load_prompt(prompts_dir, "paper_digest", "v1")
    payload = paper_input_payload(session, paper)
    input_hash = content_hash(payload)
    existing = session.execute(
        select(PaperDigest).where(
            PaperDigest.paper_id == paper.id,
            PaperDigest.input_hash == input_hash,
            PaperDigest.input_scope == DigestScope.METADATA_ABSTRACT.value,
            PaperDigest.prompt_hash == template.prompt_hash,
        )
    ).scalars().first()
    if existing is not None:
        return existing, False

    abstract = cast(str | None, payload["abstract"])
    if abstract is None:
        row = PaperDigest(
            paper_id=paper.id,
            input_hash=input_hash,
            input_scope=DigestScope.METADATA_ABSTRACT.value,
            status=DigestStatus.INSUFFICIENT_INPUT.value,
            problem=None,
            proposed_approach=None,
            core_mechanism=None,
            main_claims=[],
            methods_or_objects=[],
            application_domains=[],
            uncertainties=["No abstract is available from the current sources."],
            confidence="low",
            model=None,
            prompt_id=template.prompt_id,
            prompt_version=template.version,
            prompt_hash=template.prompt_hash,
            llm_call_id=None,
            run_id=run_id,
        )
        session.add(row)
        session.flush()
        materialize_findings(session, row, None)
        return row, True

    prompt = template.render(
        title=str(payload["title"]),
        publication_date=str(payload["publication_date"] or "unknown"),
        venue=str(payload["venue"] or "unknown"),
        topics=", ".join(cast(list[str], payload["topics"])) or "none",
        abstract=abstract,
    )
    response = await provider.generate(
        LLMRequest(
            model=model,
            system_prompt="",
            user_prompt=prompt,
            temperature=0.0,
            max_tokens=radar_config.digest_max_tokens,
            response_schema=PaperDigestOutput,
            prompt_id=template.prompt_id,
            prompt_version=template.version,
            prompt_hash=template.prompt_hash,
            stage="paper_digest",
            run_id=run_id,
        )
    )
    if not isinstance(response.parsed, PaperDigestOutput):
        raise RuntimeError(f"paper digest schema validation failed for paper {paper.id}: {response.status}")
    output = response.parsed
    row = PaperDigest(
        paper_id=paper.id,
        input_hash=input_hash,
        input_scope=DigestScope.METADATA_ABSTRACT.value,
        status=_digest_status(output),
        problem=output.problem,
        proposed_approach=output.proposed_approach,
        core_mechanism=output.core_mechanism,
        main_claims=output.main_claims,
        methods_or_objects=output.methods_or_objects,
        application_domains=output.application_domains,
        uncertainties=output.uncertainties,
        confidence=output.confidence,
        model=response.model,
        prompt_id=template.prompt_id,
        prompt_version=template.version,
        prompt_hash=template.prompt_hash,
        llm_call_id=_recent_llm_call_id(session, template.prompt_hash, run_id),
        run_id=run_id,
    )
    session.add(row)
    session.flush()
    materialize_findings(session, row, None)
    return row, True


async def assess_paper(
    session: Session,
    provider: LLMProvider,
    model: str,
    paper: Paper,
    digest: PaperDigest,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
    run_id: int | None,
    prompts_dir: str | Path | Traversable,
    radar_config: RadarConfig,
) -> tuple[PaperProfileAssessment | None, bool]:
    if digest.status == DigestStatus.INSUFFICIENT_INPUT.value:
        return None, False
    template = load_prompt(prompts_dir, "paper_impact", "v1")
    existing = session.execute(
        select(PaperProfileAssessment).where(
            PaperProfileAssessment.paper_digest_id == digest.id,
            PaperProfileAssessment.profile_version_id == profile_version.id,
            PaperProfileAssessment.prompt_hash == template.prompt_hash,
        )
    ).scalars().first()
    if existing is not None:
        materialize_findings(session, digest, existing)
        return existing, False

    digest_json = json.dumps(
        {
            "paper_id": paper.id,
            "title": paper.title,
            "problem": digest.problem,
            "proposed_approach": digest.proposed_approach,
            "core_mechanism": digest.core_mechanism,
            "main_claims": digest.main_claims,
            "methods_or_objects": digest.methods_or_objects,
            "application_domains": digest.application_domains,
            "uncertainties": digest.uncertainties,
            "input_scope": digest.input_scope,
        },
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
    )
    prompt = template.render(profile=profile_context(profile, profile_version), digest=digest_json)
    response = await provider.generate(
        LLMRequest(
            model=model,
            system_prompt="",
            user_prompt=prompt,
            temperature=0.0,
            max_tokens=radar_config.impact_max_tokens,
            response_schema=PaperImpactOutput,
            prompt_id=template.prompt_id,
            prompt_version=template.version,
            prompt_hash=template.prompt_hash,
            stage="paper_impact",
            run_id=run_id,
        )
    )
    if not isinstance(response.parsed, PaperImpactOutput):
        raise RuntimeError(f"paper impact schema validation failed for paper {paper.id}: {response.status}")
    output = response.parsed
    row = PaperProfileAssessment(
        paper_id=paper.id,
        paper_digest_id=digest.id,
        profile_version_id=profile_version.id,
        relevance=output.relevance,
        impact_types=output.impact_types,
        why_it_matters=output.why_it_matters,
        connections=output.connections,
        usable_elements=output.usable_elements,
        idea_hooks=output.idea_hooks,
        recommended_action=output.recommended_action,
        confidence=output.confidence,
        model=response.model,
        prompt_id=template.prompt_id,
        prompt_version=template.version,
        prompt_hash=template.prompt_hash,
        llm_call_id=_recent_llm_call_id(session, template.prompt_hash, run_id),
        run_id=run_id,
    )
    session.add(row)
    session.flush()
    materialize_findings(session, digest, row)
    return row, True


async def run_radar_for_paper(
    session: Session,
    provider: LLMProvider,
    model: str,
    paper: Paper,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
    run_id: int | None,
    prompts_dir: str | Path | Traversable,
    radar_config: RadarConfig,
) -> RadarPaperOutcome:
    digest, digest_created = await digest_paper(
        session, provider, model, paper, run_id, prompts_dir, radar_config
    )
    assessment, assessment_created = await assess_paper(
        session,
        provider,
        model,
        paper,
        digest,
        profile,
        profile_version,
        run_id,
        prompts_dir,
        radar_config,
    )
    return RadarPaperOutcome(
        paper_id=paper.id,
        digest_id=digest.id,
        assessment_id=assessment.id if assessment else None,
        digest_status=digest.status,
        relevance=assessment.relevance if assessment else None,
        digest_created=digest_created,
        assessment_created=assessment_created,
    )
