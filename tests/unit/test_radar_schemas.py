from __future__ import annotations

import pytest
from pydantic import ValidationError

from research_intel.radar.schemas import IdeaBatchOutput, IdeaSeedOutput, PaperDigestOutput, PaperImpactOutput


def test_partial_digest_is_valid_without_review_fields() -> None:
    digest = PaperDigestOutput(
        problem="The authors study dynamic routing.",
        proposed_approach=None,
        core_mechanism=None,
        confidence="low",
    )
    assert digest.main_claims == []


def test_empty_digest_is_invalid() -> None:
    with pytest.raises(ValidationError, match="no useful core"):
        PaperDigestOutput(confidence="low")


def test_irrelevant_impact_must_recommend_ignore() -> None:
    with pytest.raises(ValidationError, match="recommended_action"):
        PaperImpactOutput(
            relevance="irrelevant",
            why_it_matters="It does not connect to this profile.",
            recommended_action="read",
            confidence="high",
        )


def test_harmless_extra_impact_field_is_ignored() -> None:
    impact = PaperImpactOutput.model_validate(
        {
            "relevance": "direct",
            "relevance_type": "direct",
            "why_it_matters": "The method directly addresses the profile.",
            "recommended_action": "read",
            "confidence": "high",
        }
    )

    assert impact.relevance == "direct"
    assert "relevance_type" not in impact.model_dump()


def test_extra_field_does_not_hide_a_missing_required_field() -> None:
    with pytest.raises(ValidationError, match="relevance"):
        PaperImpactOutput.model_validate(
            {
                "relevance_type": "direct",
                "why_it_matters": "The method directly addresses the profile.",
                "recommended_action": "read",
                "confidence": "high",
            }
        )


def test_idea_schema_rejects_duplicate_findings() -> None:
    values = {
        "title": "A testable direction",
        "research_question": "Does A improve B?",
        "mechanism": "A changes the selection signal used by B.",
        "why_it_might_work": "The two findings expose complementary structure.",
        "first_test": "Compare the smallest implementation against B.",
        "main_uncertainty": "The signal may not generalize.",
        "expected_value": "Clarifies whether the connection is useful.",
        "source_summary": "Combines two findings.",
        "confidence": "medium",
        "sources": [
            {"finding_id": 1, "role": "method"},
            {"finding_id": 1, "role": "problem"},
        ],
    }
    with pytest.raises(ValidationError, match="distinct findings"):
        IdeaSeedOutput(**values)


def test_zero_ideas_is_a_valid_batch() -> None:
    assert IdeaBatchOutput(ideas=[]).ideas == []
