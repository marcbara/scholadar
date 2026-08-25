"""Deterministic mock provider for testing pipelines without a real LLM API."""

from __future__ import annotations

from pydantic import ValidationError

from research_intel.llm.base import LLMRequest, LLMResponse, validate_structured_json


class MockProvider:
    """Returns a canned response keyed by prompt_id, or a default echo.

    When the request carries a response_schema, validates the canned text
    against it just like a real provider would — CachedProvider trusts fresh
    (non-cached) responses to have already validated their own `parsed`
    field, so a mock that always returned parsed=None would make structured
    round-trip tests meaningless.
    """

    name = "mock"

    def __init__(self, responses: dict[str, str] | None = None) -> None:
        self._responses = responses or {}
        self.calls: list[LLMRequest] = []

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        text = self._responses.get(request.prompt_id, f"[mock response for {request.prompt_id}]")

        parsed = None
        status = "ok"
        if request.response_schema is not None:
            try:
                parsed = validate_structured_json(request.response_schema, text)
            except (ValidationError, ValueError):
                status = "schema_invalid"

        return LLMResponse(
            text=text,
            parsed=parsed,
            input_tokens=len(request.user_prompt.split()),
            output_tokens=len(text.split()),
            cost_eur=0.0,
            provider=self.name,
            model=request.model,
            cached=False,
            status=status,
            attempts=[{"text": text, "outcome": status}],
        )
