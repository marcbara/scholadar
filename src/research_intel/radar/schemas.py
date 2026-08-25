from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ConfidenceValue = Literal["low", "medium", "high"]
RelevanceValue = Literal["direct", "adjacent", "weak", "irrelevant"]
ActionValue = Literal["ignore", "watch", "read", "use", "investigate_now"]
ImpactValue = Literal["method", "problem", "evidence", "capability", "threat", "opportunity", "context"]
IdeaRoleValue = Literal["problem", "method", "evidence", "inspiration", "tension"]


class _StructuredOutput(BaseModel):
    # Required fields, enums, and validators stay strict. Unknown fields are
    # projected away so one harmless duplicate key cannot discard an otherwise
    # valid radar result or stop a batch.
    model_config = ConfigDict(extra="ignore")


class PaperDigestOutput(_StructuredOutput):
    problem: str | None = None
    proposed_approach: str | None = None
    core_mechanism: str | None = None
    main_claims: list[str] = Field(default_factory=list, max_length=6)
    methods_or_objects: list[str] = Field(default_factory=list, max_length=10)
    application_domains: list[str] = Field(default_factory=list, max_length=8)
    uncertainties: list[str] = Field(default_factory=list, max_length=5)
    confidence: ConfidenceValue

    @field_validator("problem", "proposed_approach", "core_mechanism")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("main_claims", "methods_or_objects", "application_domains", "uncertainties")
    @classmethod
    def _strip_lists(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]

    @model_validator(mode="after")
    def _has_useful_core(self) -> PaperDigestOutput:
        if not any((self.problem, self.proposed_approach, self.core_mechanism, self.main_claims)):
            raise ValueError("digest has no useful core content")
        return self


class PaperImpactOutput(_StructuredOutput):
    relevance: RelevanceValue
    impact_types: list[ImpactValue] = Field(default_factory=list, max_length=7)
    why_it_matters: str
    connections: list[str] = Field(default_factory=list, max_length=6)
    usable_elements: list[str] = Field(default_factory=list, max_length=6)
    idea_hooks: list[str] = Field(default_factory=list, max_length=5)
    recommended_action: ActionValue
    confidence: ConfidenceValue

    @field_validator("why_it_matters")
    @classmethod
    def _reason_not_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("why_it_matters must not be empty")
        return value

    @field_validator("connections", "usable_elements", "idea_hooks")
    @classmethod
    def _clean_lists(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]

    @model_validator(mode="after")
    def _irrelevant_is_actionable(self) -> PaperImpactOutput:
        if self.relevance == "irrelevant" and self.recommended_action != "ignore":
            raise ValueError("an irrelevant paper must have recommended_action='ignore'")
        if self.relevance == "irrelevant" and (self.usable_elements or self.idea_hooks):
            raise ValueError("an irrelevant paper cannot claim usable elements or idea hooks")
        return self


class IdeaSourceOutput(_StructuredOutput):
    finding_id: int = Field(gt=0)
    role: IdeaRoleValue


class IdeaSeedOutput(_StructuredOutput):
    title: str
    research_question: str
    mechanism: str
    why_it_might_work: str
    first_test: str
    main_uncertainty: str
    expected_value: str
    source_summary: str
    confidence: ConfidenceValue
    sources: list[IdeaSourceOutput] = Field(min_length=2, max_length=8)

    @field_validator(
        "title",
        "research_question",
        "mechanism",
        "why_it_might_work",
        "first_test",
        "main_uncertainty",
        "expected_value",
        "source_summary",
    )
    @classmethod
    def _required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idea text fields must not be empty")
        return value

    @model_validator(mode="after")
    def _unique_findings(self) -> IdeaSeedOutput:
        ids = [source.finding_id for source in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("idea sources must reference distinct findings")
        return self


class IdeaBatchOutput(_StructuredOutput):
    ideas: list[IdeaSeedOutput] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def _unique_titles(self) -> IdeaBatchOutput:
        titles = [idea.title.casefold() for idea in self.ideas]
        if len(titles) != len(set(titles)):
            raise ValueError("idea titles must be distinct within a batch")
        return self
