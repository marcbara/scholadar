"""Response cache layered over any LLMProvider.

Cache = query over `llm_calls`, not a separate store: one table gives audit
trail, cost attribution, and cache in a single place. The current concurrency
model uses a single LLM worker and does not provide cache-stampede protection.
A cache hit still writes an audit row with status='cache_hit'.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from research_intel.llm.base import (
    LLMAttemptFailure,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    validate_structured_json,
)
from research_intel.llm.schema_repair import SCHEMA_REPAIR_PROMPT, STRUCTURED_OUTPUT_PROMPT
from research_intel.log import get_logger
from research_intel.models.llm_call import LLMCall

logger = get_logger(component="llm.cache")


def compute_cache_key(provider_name: str, request: LLMRequest) -> str:
    # Schema fingerprint is the canonical JSON schema, not just the class
    # name: two same-named models from different
    # modules must not collide, and changing a schema's fields/constraints
    # without renaming the class must invalidate the cache.
    schema_fingerprint = (
        json.dumps(request.response_schema.model_json_schema(), sort_keys=True)
        if request.response_schema
        else None
    )
    fingerprint = {
        "provider": provider_name,
        "model": request.model,
        "prompt_hash": request.prompt_hash,
        "system_prompt": request.system_prompt,
        "user_prompt": request.user_prompt,
        "temperature": request.temperature,
        "max_tokens": request.max_tokens,
        "response_schema": schema_fingerprint,
        "structured_output_prompt_hash": (
            STRUCTURED_OUTPUT_PROMPT.prompt_hash if request.response_schema else None
        ),
        # Any structured request might trigger schema repair, whose wording is
        # a real input to the eventual output,
        # so a change to the shared repair template must invalidate cached
        # entries for every structured request, not only previously repaired ones.
        "repair_prompt_hash": SCHEMA_REPAIR_PROMPT.prompt_hash if request.response_schema else None,
    }
    canonical = json.dumps(fingerprint, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _request_body(request: LLMRequest) -> dict:
    body: dict[str, object] = {
        "system_prompt": request.system_prompt,
        "user_prompt": request.user_prompt,
    }
    if request.response_schema is not None:
        body.update(
            response_schema=request.response_schema.model_json_schema(),
            structured_output_prompt={
                "id": STRUCTURED_OUTPUT_PROMPT.prompt_id,
                "version": STRUCTURED_OUTPUT_PROMPT.version,
                "hash": STRUCTURED_OUTPUT_PROMPT.prompt_hash,
            },
            schema_repair_prompt={
                "id": SCHEMA_REPAIR_PROMPT.prompt_id,
                "version": SCHEMA_REPAIR_PROMPT.version,
                "hash": SCHEMA_REPAIR_PROMPT.prompt_hash,
            },
        )
    return body


class CachedProvider:
    def __init__(
        self,
        inner: LLMProvider,
        session_factory: sessionmaker[Session],
    ) -> None:
        self._inner = inner
        self._session_factory = session_factory
        self.name = inner.name

    def _record(self, request: LLMRequest, cache_key: str, **overrides: object) -> None:
        defaults: dict[str, object] = dict(
            run_id=request.run_id,
            provider=self._inner.name,
            model=request.model,
            prompt_id=request.prompt_id,
            prompt_version=request.prompt_version,
            prompt_hash=request.prompt_hash,
            cache_key=cache_key,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            request_body=_request_body(request),
            response_body=None,
            input_tokens=None,
            output_tokens=None,
            cost_eur=None,
            status="failed",
            stage=request.stage,
        )
        defaults.update(overrides)
        with self._session_factory() as session:
            session.add(LLMCall(**defaults))
            session.commit()

    async def generate(self, request: LLMRequest) -> LLMResponse:
        cache_key = compute_cache_key(self._inner.name, request)

        with self._session_factory() as session:
            # Newest usable entry, not oldest: if the
            # oldest matching row no longer validates, always picking
            # "oldest" would keep re-selecting that same stale row forever
            # even after a fresh valid row gets inserted below. Newest-first
            # means a freshly-cached valid response is what future hits see.
            cached_row = session.execute(
                select(LLMCall)
                .where(LLMCall.cache_key == cache_key, LLMCall.status.in_(("ok", "repaired")))
                .order_by(LLMCall.created_at.desc())
            ).scalars().first()

        if cached_row is not None:
            cached_text = cached_row.response_body.get("text", "") if cached_row.response_body else ""
            cached_attempts = (
                cached_row.response_body.get("attempts", []) if cached_row.response_body else []
            )

            # Revalidate against the REQUESTED schema — never return a cache
            # hit whose `parsed` silently differs from a fresh call's
            # semantics.
            parsed = None
            if request.response_schema is not None:
                try:
                    parsed = validate_structured_json(request.response_schema, cached_text)
                except (ValidationError, ValueError) as exc:
                    logger.bind(cache_key=cache_key, error=str(exc)).warning(
                        "llm.cache.stale_entry_failed_revalidation"
                    )
                    cached_row = None  # fall through to a fresh call below

            if cached_row is not None:
                self._record(
                    request,
                    cache_key,
                    response_body=cached_row.response_body,
                    input_tokens=0,
                    output_tokens=0,
                    cost_eur=0,
                    status="cache_hit",
                )
                return LLMResponse(
                    text=cached_text,
                    parsed=parsed,
                    input_tokens=0,
                    output_tokens=0,
                    cost_eur=0.0,
                    provider=self._inner.name,
                    model=request.model,
                    cached=True,
                    status="cache_hit",
                    attempts=cached_attempts,
                )

        try:
            response = await self._inner.generate(request)
        except LLMAttemptFailure as exc:
            # A partial failure that still incurred real cost (e.g. a billed
            # schema-invalid first attempt whose repair call then failed on
            # transport) — persist the ACTUAL partial cost/tokens/attempts,
            # not zeros.
            self._record(
                request,
                cache_key,
                status="failed",
                response_body={"error": str(exc), "attempts": exc.attempts},
                input_tokens=exc.input_tokens,
                output_tokens=exc.output_tokens,
                cost_eur=exc.cost_eur,
            )
            raise
        except Exception as exc:  # noqa: BLE001 — any transport/provider failure must be audited
            self._record(
                request,
                cache_key,
                status="failed",
                response_body={"error": f"{type(exc).__name__}: {exc}"},
                input_tokens=0,
                output_tokens=0,
                cost_eur=0,
            )
            raise

        self._record(
            request,
            cache_key,
            response_body={"text": response.text, "attempts": response.attempts},
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cost_eur=response.cost_eur,
            status=response.status,
        )
        return response
