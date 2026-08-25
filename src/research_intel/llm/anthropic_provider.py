"""Anthropic provider. Structured calls receive the exact JSON Schema and are
validated against it. On failure, one repair attempt receives the schema and
validation error; a second failure is returned without fabricating fields.

Every raw external attempt (initial + repair) is preserved in
LLMResponse.attempts so nothing is silently discarded when only the final
result is used downstream. Retryable transport failures get bounded backoff;
a terminal failure is raised so CachedProvider can persist a failed audit row.
"""

from __future__ import annotations

import json

from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic, BadRequestError, RateLimitError
from pydantic import ValidationError
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from research_intel.llm.base import LLMAttemptFailure, LLMRequest, LLMResponse, validate_structured_json
from research_intel.llm.schema_repair import SCHEMA_REPAIR_PROMPT, render_structured_output_prompt


def _is_retryable_anthropic_error(exc: BaseException) -> bool:
    # Retryable: connection failures, rate limits, and transient 5xx.
    # NOT retryable: permanent 4xx (400 bad request, 401/403 auth, 404, ...)
    # because retrying those repeats the same failure and burns budget/time.
    if isinstance(exc, RateLimitError | APIConnectionError):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code >= 500
    return False


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, price_table: dict[str, dict[str, float]]) -> None:
        self._client = AsyncAnthropic(api_key=api_key)
        self._price_table = price_table  # {model: {"input": eur/Mtok, "output": eur/Mtok}}
        # Newer models (e.g. claude-sonnet-5) reject `temperature` outright
        # rather than accepting-and-ignoring it. Discovered per-model at
        # call time rather than hardcoded, so this doesn't need updating
        # every time a new model ships with different parameter support.
        self._models_without_temperature_support: set[str] = set()

    def _cost_eur(self, model: str, input_tokens: int, output_tokens: int) -> float:
        prices = self._price_table.get(model)
        if prices is None:
            raise ValueError(f"No price entry for Anthropic model '{model}'")
        return (input_tokens / 1_000_000) * prices["input"] + (
            output_tokens / 1_000_000
        ) * prices["output"]

    @retry(
        retry=retry_if_exception(_is_retryable_anthropic_error),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=1, min=1, max=20),
        reraise=True,
    )
    async def _call(self, request: LLMRequest, user_prompt: str) -> dict:
        kwargs: dict = dict(
            model=request.model,
            system=request.system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
            max_tokens=request.max_tokens,
        )
        if request.temperature is not None and request.model not in self._models_without_temperature_support:
            kwargs["temperature"] = request.temperature

        try:
            response = await self._client.messages.create(**kwargs)
        except BadRequestError as exc:
            message = str(exc).lower()
            if "temperature" in kwargs and "temperature" in message and "deprecated" in message:
                self._models_without_temperature_support.add(request.model)
                kwargs.pop("temperature")
                response = await self._client.messages.create(**kwargs)
            else:
                raise
        text = "".join(block.text for block in response.content if block.type == "text")
        return {
            "text": text,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "provider_response_id": getattr(response, "id", None),
            "stop_reason": getattr(response, "stop_reason", None),
        }

    async def generate(self, request: LLMRequest) -> LLMResponse:
        schema = request.response_schema
        effective_prompt = (
            request.user_prompt
            if schema is None
            else render_structured_output_prompt(request.user_prompt, schema)
        )
        call = await self._call(request, effective_prompt)
        text, in_tok, out_tok = call["text"], call["input_tokens"], call["output_tokens"]

        if schema is None:
            return LLMResponse(
                text=text,
                parsed=None,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_eur=self._cost_eur(request.model, in_tok, out_tok),
                provider=self.name,
                model=request.model,
                cached=False,
                status="ok",
                attempts=[{**call, "outcome": "ok"}],
            )

        try:
            parsed = validate_structured_json(schema, text)
            return LLMResponse(
                text=text,
                parsed=parsed,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_eur=self._cost_eur(request.model, in_tok, out_tok),
                provider=self.name,
                model=request.model,
                cached=False,
                status="ok",
                attempts=[{**call, "outcome": "ok"}],
            )
        except (ValidationError, json.JSONDecodeError) as exc:
            first_attempt = {**call, "outcome": "schema_invalid", "validation_error": str(exc)}

            # One structured repair attempt, then fail without fabricating.
            # The shared versioned prompt has id/version/hash provenance, and
            # `llm/cache.py` can fold its hash into the cache key.
            repair_prompt = SCHEMA_REPAIR_PROMPT.render(
                original_prompt=effective_prompt, validation_error=str(exc)
            )
            try:
                repair_call = await self._call(request, repair_prompt)
            except Exception as transport_exc:
                # The first attempt already incurred real cost. A bare transport
                # exception would lose it from the audit trail, so carry it in
                # a typed wrapper.
                raise LLMAttemptFailure(
                    f"repair call failed after a billable first attempt: {transport_exc}",
                    attempts=[first_attempt],
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_eur=self._cost_eur(request.model, in_tok, out_tok),
                ) from transport_exc
            repair_provenance = {
                "repair_prompt_id": SCHEMA_REPAIR_PROMPT.prompt_id,
                "repair_prompt_version": SCHEMA_REPAIR_PROMPT.version,
                "repair_prompt_hash": SCHEMA_REPAIR_PROMPT.prompt_hash,
            }
            total_in = in_tok + repair_call["input_tokens"]
            total_out = out_tok + repair_call["output_tokens"]
            try:
                parsed = validate_structured_json(schema, repair_call["text"])
                return LLMResponse(
                    text=repair_call["text"],
                    parsed=parsed,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    cost_eur=self._cost_eur(request.model, total_in, total_out),
                    provider=self.name,
                    model=request.model,
                    cached=False,
                    status="repaired",
                    attempts=[
                        first_attempt,
                        {**repair_call, **repair_provenance, "outcome": "repaired"},
                    ],
                )
            except (ValidationError, json.JSONDecodeError) as repair_exc:
                return LLMResponse(
                    text=repair_call["text"],
                    parsed=None,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    cost_eur=self._cost_eur(request.model, total_in, total_out),
                    provider=self.name,
                    model=request.model,
                    cached=False,
                    status="failed",
                    attempts=[
                        first_attempt,
                        {
                            **repair_call,
                            **repair_provenance,
                            "outcome": "schema_invalid",
                            "validation_error": str(repair_exc),
                        },
                    ],
                )
