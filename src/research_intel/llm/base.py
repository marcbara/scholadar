"""LLM provider abstraction.

Provenance fields (prompt_id, prompt_version, prompt_hash, stage, run_id) are
first-class on LLMRequest rather than untyped metadata. They are mandatory
inputs to the cache key and audit trail.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel

ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True)
class LLMRequest:
    model: str
    system_prompt: str
    user_prompt: str
    temperature: float | None
    max_tokens: int
    response_schema: type[BaseModel] | None  # None => free text
    prompt_id: str
    prompt_version: str
    prompt_hash: str
    stage: str
    run_id: int | None
    metadata: dict = field(default_factory=dict)  # optional diagnostics only


@dataclass(frozen=True)
class LLMResponse:
    text: str
    parsed: BaseModel | None
    input_tokens: int
    output_tokens: int
    cost_eur: float
    provider: str
    model: str
    cached: bool
    status: str  # 'ok' | 'schema_invalid' | 'repaired' | 'failed' | 'cache_hit'
    # Every raw external attempt for this logical request, e.g.
    # [{"outcome": "schema_invalid", "text": ..., "input_tokens":
    # ..., "output_tokens": ..., "provider_response_id": ...}, {"outcome":
    # "repaired", ...}]. Never discarded, even when only the final text/parsed
    # result is used downstream. Persisted verbatim into llm_calls.response_body.
    attempts: list[dict] = field(default_factory=list)


class BudgetExhausted(Exception):
    """Raised by BudgetedProvider when a configured cost cap would be
    exceeded. Callers must persist state and stop gracefully."""


class LLMAttemptFailure(Exception):
    """Raised instead of a bare transport exception when the request fails
    AFTER an earlier attempt already incurred real, billable cost — e.g. a
    schema-invalid first response (billed) followed by a repair call whose
    transport fails entirely. Carries the
    partial attempt history and its actual cost/tokens so CachedProvider can
    persist an accurate failed audit row instead of one showing zero usage
    for work that really happened and really cost money."""

    def __init__(
        self,
        message: str,
        *,
        attempts: list[dict],
        input_tokens: int,
        output_tokens: int,
        cost_eur: float,
    ) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cost_eur = cost_eur


class LLMProvider(Protocol):
    name: str

    async def generate(self, request: LLMRequest) -> LLMResponse: ...


def structured_json_text(text: str) -> str:
    """Remove a whole Markdown fence before structured JSON parsing.

    Models occasionally wrap an otherwise valid structured response in
    ```json despite an explicit JSON-only instruction. Accept that narrow
    presentation wrapper while continuing to reject prose before/after the
    object or partial JSON extraction.

    Shared (not Anthropic-specific) because CachedProvider's cache-hit
    revalidation must apply the identical normalization a fresh call's own
    validation would apply — otherwise a fence-wrapped cached response fails
    revalidation on every hit and silently falls through to a fresh, billable
    call instead of actually being reused.
    """
    stripped = text.strip()
    if not stripped.startswith("```") or not stripped.endswith("```"):
        return stripped

    first_newline = stripped.find("\n")
    if first_newline == -1:
        return stripped
    opening = stripped[:first_newline].strip().lower()
    if opening not in {"```", "```json"}:
        return stripped
    return stripped[first_newline + 1 : -3].strip()


def validate_structured_json(schema: type[ModelT], text: str) -> ModelT:
    """Parse a structured response and validate it against ``schema``.

    ``json.loads(..., strict=False)`` tolerates only one common model transport
    defect beyond normal JSON: literal control characters inside JSON strings
    (most often an unescaped newline). It does not recover truncated objects,
    extract JSON from surrounding prose, or relax the Pydantic schema. Parsing
    to a Python value first also gives fresh responses and cache hits identical
    validation semantics.
    """
    payload = json.loads(structured_json_text(text), strict=False)
    return schema.model_validate(payload)
