from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import cast

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from research_intel.config import RadarConfig
from research_intel.llm.base import LLMProvider, LLMRequest
from research_intel.llm.prompts import load_prompt
from research_intel.models.enums import IdeaSeedStatus
from research_intel.models.paper import Paper
from research_intel.models.radar import (
    Finding,
    IdeaSeed,
    IdeaSeedSource,
    PaperFeedback,
    PaperProfileAssessment,
    ResearchProfile,
    ResearchProfileVersion,
)
from research_intel.radar.bibliography import versioned_duplicate_paper_ids
from research_intel.radar.pipeline import _recent_llm_call_id, content_hash
from research_intel.radar.profiles import profile_context
from research_intel.radar.schemas import IdeaBatchOutput

_RELEVANCE_ORDER = {"direct": 0, "adjacent": 1}
_ACTION_ORDER = {"investigate_now": 0, "use": 1, "read": 2, "watch": 3, "ignore": 4}
_FINDING_ORDER = {
    "idea_hook": 0,
    "mechanism": 1,
    "method_object": 2,
    "problem": 3,
    "approach": 4,
    "claim": 5,
    "application": 6,
    "uncertainty": 7,
}


@dataclass(frozen=True)
class IdeaGenerationOutcome:
    status: str  # generated | skipped_existing | insufficient_sources | no_ideas
    idea_ids: list[int]
    source_papers: int
    source_findings: int


def _candidate_findings(
    session: Session,
    profile_version: ResearchProfileVersion,
    prompts_dir: str | Path | Traversable,
    *,
    since: date | None,
    max_papers: int,
    max_findings: int,
) -> tuple[list[dict[str, object]], dict[int, Finding]]:
    impact_prompt = load_prompt(prompts_dir, "paper_impact", "v1")
    statement = (
        select(PaperProfileAssessment, Paper)
        .join(Paper, Paper.id == PaperProfileAssessment.paper_id)
        .where(
            PaperProfileAssessment.profile_version_id == profile_version.id,
            PaperProfileAssessment.prompt_hash == impact_prompt.prompt_hash,
            PaperProfileAssessment.relevance.in_(("direct", "adjacent")),
            PaperProfileAssessment.recommended_action != "ignore",
            ~exists().where(
                PaperFeedback.profile_id == profile_version.profile_id,
                PaperFeedback.paper_id == Paper.id,
                PaperFeedback.status == "irrelevant",
            ),
        )
    )
    if since is not None:
        statement = statement.where(Paper.publication_date >= since)
    rows = list(session.execute(statement).all())
    duplicate_ids = versioned_duplicate_paper_ids([row[1] for row in rows])
    rows = [row for row in rows if row[1].id not in duplicate_ids]
    rows.sort(
        key=lambda row: (
            _RELEVANCE_ORDER.get(row[0].relevance, 9),
            _ACTION_ORDER.get(row[0].recommended_action, 9),
            -(row[1].publication_date.toordinal() if row[1].publication_date else 0),
            row[1].id,
        )
    )
    rows = rows[:max_papers]

    per_paper: list[tuple[PaperProfileAssessment, Paper, list[Finding]]] = []
    for assessment, paper in rows:
        findings = list(
            session.execute(
                select(Finding).where(
                    Finding.paper_digest_id == assessment.paper_digest_id,
                    or_(
                        Finding.paper_profile_assessment_id.is_(None),
                        Finding.paper_profile_assessment_id == assessment.id,
                    ),
                )
            ).scalars()
        )
        findings.sort(key=lambda item: (_FINDING_ORDER.get(item.kind, 99), item.ordinal, item.id))
        per_paper.append((assessment, paper, findings))

    selected: list[dict[str, object]] = []
    by_id: dict[int, Finding] = {}
    offset = 0
    while len(selected) < max_findings:
        added = False
        for assessment, paper, findings in per_paper:
            if offset >= len(findings):
                continue
            finding = findings[offset]
            selected.append(
                {
                    "finding_id": finding.id,
                    "paper_id": paper.id,
                    "paper_title": paper.title,
                    "paper_date": paper.publication_date.isoformat() if paper.publication_date else None,
                    "relevance": assessment.relevance,
                    "recommended_action": assessment.recommended_action,
                    "kind": finding.kind,
                    "statement": finding.statement,
                }
            )
            by_id[finding.id] = finding
            added = True
            if len(selected) >= max_findings:
                break
        if not added:
            break
        offset += 1
    return selected, by_id


async def generate_ideas(
    session: Session,
    provider: LLMProvider,
    model: str,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
    run_id: int | None,
    prompts_dir: str | Path | Traversable,
    radar_config: RadarConfig,
    *,
    since: date | None = None,
    max_papers: int | None = None,
) -> IdeaGenerationOutcome:
    findings_payload, findings_by_id = _candidate_findings(
        session,
        profile_version,
        prompts_dir,
        since=since,
        max_papers=max_papers or radar_config.default_max_papers,
        max_findings=radar_config.max_findings_for_ideas,
    )
    paper_ids = {cast(int, item["paper_id"]) for item in findings_payload}
    if len(paper_ids) < 2:
        return IdeaGenerationOutcome("insufficient_sources", [], len(paper_ids), len(findings_payload))

    template = load_prompt(prompts_dir, "idea_mixer", "v2")
    logical_input = {
        "profile_hash": profile_version.profile_hash,
        "findings": findings_payload,
    }
    input_hash = content_hash(logical_input)
    existing = list(
        session.execute(
            select(IdeaSeed).where(
                IdeaSeed.profile_version_id == profile_version.id,
                IdeaSeed.input_hash == input_hash,
                IdeaSeed.prompt_hash == template.prompt_hash,
            )
        ).scalars()
    )
    if existing:
        return IdeaGenerationOutcome(
            "skipped_existing", [row.id for row in existing], len(paper_ids), len(findings_payload)
        )

    prompt = template.render(
        profile=profile_context(profile, profile_version),
        findings=json.dumps(findings_payload, ensure_ascii=False, sort_keys=True, indent=2),
    )
    response = await provider.generate(
        LLMRequest(
            model=model,
            system_prompt="",
            user_prompt=prompt,
            temperature=0.2,
            max_tokens=radar_config.ideas_max_tokens,
            response_schema=IdeaBatchOutput,
            prompt_id=template.prompt_id,
            prompt_version=template.version,
            prompt_hash=template.prompt_hash,
            stage="idea_mixer",
            run_id=run_id,
        )
    )
    if not isinstance(response.parsed, IdeaBatchOutput):
        raise RuntimeError(f"idea mixer schema validation failed: {response.status}")

    call_id = _recent_llm_call_id(session, template.prompt_hash, run_id)
    idea_ids: list[int] = []
    for output in response.parsed.ideas:
        source_findings: list[Finding] = []
        valid = True
        for source in output.sources:
            finding = findings_by_id.get(source.finding_id)
            if finding is None:
                valid = False
                break
            source_findings.append(finding)
        if not valid or len({finding.paper_id for finding in source_findings}) < 2:
            continue

        row = IdeaSeed(
            profile_version_id=profile_version.id,
            status=IdeaSeedStatus.PROPOSED.value,
            title=output.title,
            research_question=output.research_question,
            mechanism=output.mechanism,
            why_it_might_work=output.why_it_might_work,
            first_test=output.first_test,
            main_uncertainty=output.main_uncertainty,
            expected_value=output.expected_value,
            source_summary=output.source_summary,
            confidence=output.confidence,
            input_hash=input_hash,
            model=response.model,
            prompt_id=template.prompt_id,
            prompt_version=template.version,
            prompt_hash=template.prompt_hash,
            llm_call_id=call_id,
            run_id=run_id,
        )
        session.add(row)
        session.flush()
        for source in output.sources:
            session.add(
                IdeaSeedSource(
                    idea_seed_id=row.id,
                    finding_id=source.finding_id,
                    role=source.role,
                )
            )
        idea_ids.append(row.id)

    status = "generated" if idea_ids else "no_ideas"
    return IdeaGenerationOutcome(status, idea_ids, len(paper_ids), len(findings_payload))
