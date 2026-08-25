from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import select

from research_intel.config import RadarConfig
from research_intel.llm.mock_provider import MockProvider
from research_intel.models.enums import IngestionStatus
from research_intel.models.paper import Author, Paper, PaperAuthor
from research_intel.models.radar import (
    Finding,
    IdeaSeed,
    IdeaSeedSource,
    PaperDigest,
    PaperProfileAssessment,
    ResearchProfileVersion,
)
from research_intel.radar.brief import render_brief
from research_intel.radar.ideas import generate_ideas
from research_intel.radar.pipeline import run_radar_for_paper
from research_intel.radar.profiles import ResearchProfileDefinition, current_profile_version, upsert_profile
from research_intel.resources import prompts_root

pytestmark = pytest.mark.integration
PROMPTS_DIR = prompts_root()

DIGEST_JSON = json.dumps(
    {
        "problem": "The authors study state-dependent search decisions.",
        "proposed_approach": "The authors propose selecting operators from learned state signals.",
        "core_mechanism": "A learned policy maps search state to an operator.",
        "main_claims": ["The authors report improved search efficiency."],
        "methods_or_objects": ["operator selection policy"],
        "application_domains": ["combinatorial optimization"],
        "uncertainties": ["The abstract does not describe behavior outside the tested domain."],
        "confidence": "medium",
    }
)
IMPACT_JSON = json.dumps(
    {
        "relevance": "direct",
        "impact_types": ["method", "opportunity"],
        "why_it_matters": "It directly informs the profile's operator-selection question.",
        "connections": ["Uses the state-dependent signal in the current hypothesis."],
        "usable_elements": ["operator selection policy"],
        "idea_hooks": ["Test the policy with uncertainty-aware state features."],
        "recommended_action": "use",
        "confidence": "high",
    }
)


def _profile(slug: str, question: str = "Can state signals improve search decisions?"):
    return ResearchProfileDefinition(
        slug=slug,
        name=f"Profile {slug}",
        description="A test research line.",
        research_questions=[question],
        domains=["combinatorial optimization"],
        current_hypotheses=["Operator choice should depend on search state."],
    )


def _paper(title: str, abstract: str | None) -> Paper:
    return Paper(
        title=title,
        abstract=abstract,
        publication_date=date(2026, 8, 1),
        venue="Journal of Search Systems",
        ingestion_status=IngestionStatus.NORMALIZED.value,
    )


async def test_digest_is_profile_independent_but_impact_is_not(session_factory) -> None:
    provider = MockProvider({"paper_digest": DIGEST_JSON, "paper_impact": IMPACT_JSON})
    with session_factory() as session:
        paper = _paper("Learned operator selection", "We learn operator choices from search state.")
        session.add(paper)
        session.flush()
        profile_a, version_a, _ = upsert_profile(session, _profile("line-a"))
        profile_b, version_b, _ = upsert_profile(
            session, _profile("line-b", "Can learned policies improve scheduling?")
        )
        await run_radar_for_paper(
            session, provider, "mock", paper, profile_a, version_a, None, PROMPTS_DIR, RadarConfig()
        )
        await run_radar_for_paper(
            session, provider, "mock", paper, profile_b, version_b, None, PROMPTS_DIR, RadarConfig()
        )
        session.commit()

    with session_factory() as session:
        assert len(list(session.execute(select(PaperDigest)).scalars())) == 1
        assessments = list(session.execute(select(PaperProfileAssessment)).scalars())
        assert len(assessments) == 2
        assert {row.profile_version_id for row in assessments} == {version_a.id, version_b.id}
    assert [call.prompt_id for call in provider.calls].count("paper_digest") == 1
    assert [call.prompt_id for call in provider.calls].count("paper_impact") == 2


async def test_missing_abstract_is_insufficient_without_llm_spend(session_factory) -> None:
    provider = MockProvider({"paper_digest": DIGEST_JSON, "paper_impact": IMPACT_JSON})
    with session_factory() as session:
        paper = _paper("Metadata-only paper", None)
        session.add(paper)
        session.flush()
        profile, version, _ = upsert_profile(session, _profile("metadata-line"))
        outcome = await run_radar_for_paper(
            session, provider, "mock", paper, profile, version, None, PROMPTS_DIR, RadarConfig()
        )
        session.commit()
    assert outcome.digest_status == "insufficient_input"
    assert outcome.assessment_id is None
    assert provider.calls == []


async def test_sourced_idea_and_brief_complete_the_vertical_slice(session_factory) -> None:
    provider = MockProvider({"paper_digest": DIGEST_JSON, "paper_impact": IMPACT_JSON})
    with session_factory() as session:
        profile, version, _ = upsert_profile(session, _profile("idea-line"))
        papers = [
            _paper("Paper A", "We learn operator choices from state."),
            _paper("Paper B", "We quantify uncertainty in search signals."),
        ]
        session.add_all(papers)
        session.flush()
        authors = [Author(display_name="Ada Search"), Author(display_name="Bruno Risk")]
        session.add_all(authors)
        session.flush()
        session.add_all(
            [
                PaperAuthor(paper_id=papers[0].id, author_id=authors[0].id, author_position=0),
                PaperAuthor(paper_id=papers[1].id, author_id=authors[1].id, author_position=0),
            ]
        )
        for paper in papers:
            await run_radar_for_paper(
                session, provider, "mock", paper, profile, version, None, PROMPTS_DIR, RadarConfig()
            )
        session.flush()
        findings = list(
            session.execute(
                select(Finding).where(Finding.kind == "idea_hook").order_by(Finding.paper_id)
            ).scalars()
        )
        assert len({finding.paper_id for finding in findings}) == 2
        idea_json = json.dumps(
            {
                "ideas": [
                    {
                        "title": "Uncertainty-aware operator selection",
                        "research_question": "Do uncertainty-aware signals improve operator selection?",
                        "mechanism": "Use calibrated uncertainty to gate state-dependent operator choices.",
                        "why_it_might_work": "The two papers expose complementary control signals.",
                        "first_test": "Add one uncertainty feature to a small operator-selection baseline.",
                        "main_uncertainty": "Calibration may fail under distribution shift.",
                        "expected_value": "Tests whether uncertainty is useful inside the search loop.",
                        "source_summary": "Combines learned operator choice with uncertainty-aware signals.",
                        "confidence": "medium",
                        "sources": [
                            {"finding_id": findings[0].id, "role": "method"},
                            {"finding_id": findings[1].id, "role": "inspiration"},
                        ],
                    }
                ]
            }
        )
        idea_provider = MockProvider({"idea_mixer": idea_json})
        outcome = await generate_ideas(
            session,
            idea_provider,
            "mock-strong",
            profile,
            version,
            None,
            PROMPTS_DIR,
            RadarConfig(),
        )
        session.commit()
        markdown = render_brief(session, profile, version)

    assert outcome.status == "generated"
    with session_factory() as session:
        assert len(list(session.execute(select(IdeaSeed)).scalars())) == 1
        assert len(list(session.execute(select(IdeaSeedSource)).scalars())) == 2
    assert "Uncertainty-aware operator selection" in markdown
    assert "Paper A" in markdown and "Paper B" in markdown
    assert "- Authors: Ada Search" in markdown
    assert "- Venue: Journal of Search Systems" in markdown
    assert "Paper A — Ada Search:" in markdown
    assert "Paper B — Bruno Risk:" in markdown


def test_profile_upsert_is_idempotent_and_changes_create_a_version(session_factory) -> None:
    with session_factory() as session:
        _, first, created = upsert_profile(session, _profile("versioned"))
        _, unchanged, created_again = upsert_profile(session, _profile("versioned"))
        _, second, changed = upsert_profile(
            session, _profile("versioned", "Can a different method solve the same problem?")
        )
        session.commit()
        assert created and not created_again and changed
        assert first.id == unchanged.id
        assert (first.version, second.version) == (1, 2)
        assert len(list(session.execute(select(ResearchProfileVersion)).scalars())) == 2
        current = current_profile_version(session, "versioned")[1]
        assert current.id == second.id
