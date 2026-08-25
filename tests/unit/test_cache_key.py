from __future__ import annotations

import dataclasses

import pytest
from pydantic import BaseModel

from research_intel.llm.base import LLMRequest
from research_intel.llm.cache import compute_cache_key


class DummySchema(BaseModel):
    answer: str


def _request(**overrides: object) -> LLMRequest:
    defaults = dict(
        model="claude-sonnet-5",
        system_prompt="sys",
        user_prompt="user",
        temperature=0.0,
        max_tokens=100,
        response_schema=None,
        prompt_id="p",
        prompt_version="v1",
        prompt_hash="hash123",
        stage="test",
        run_id=None,
    )
    defaults.update(overrides)
    return LLMRequest(**defaults)


def test_same_inputs_produce_same_key() -> None:
    a = compute_cache_key("anthropic", _request())
    b = compute_cache_key("anthropic", _request())
    assert a == b


def test_different_provider_changes_key() -> None:
    a = compute_cache_key("anthropic", _request())
    b = compute_cache_key("openai", _request())
    assert a != b


def test_different_temperature_changes_key() -> None:
    a = compute_cache_key("anthropic", _request(temperature=0.0))
    b = compute_cache_key("anthropic", _request(temperature=0.7))
    assert a != b


def test_different_max_tokens_changes_key() -> None:
    a = compute_cache_key("anthropic", _request(max_tokens=100))
    b = compute_cache_key("anthropic", _request(max_tokens=200))
    assert a != b


def test_different_prompt_hash_changes_key() -> None:
    a = compute_cache_key("anthropic", _request(prompt_hash="hash123"))
    b = compute_cache_key("anthropic", _request(prompt_hash="hash456"))
    assert a != b


def test_different_schema_changes_key() -> None:
    a = compute_cache_key("anthropic", _request(response_schema=None))
    b = compute_cache_key("anthropic", _request(response_schema=DummySchema))
    assert a != b


def test_run_id_and_stage_do_not_affect_key() -> None:
    """run_id/stage are audit metadata, not cache-relevant parameters —
    two calls for the same prompt in different runs should still hit cache."""
    a = compute_cache_key("anthropic", _request(run_id=1, stage="ingest"))
    b = compute_cache_key("anthropic", _request(run_id=2, stage="daily"))
    assert a == b


def test_repair_prompt_hash_change_invalidates_structured_request_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every structured request key must depend on the repair template."""
    import research_intel.llm.cache as cache_module

    original = cache_module.SCHEMA_REPAIR_PROMPT
    changed = dataclasses.replace(original, prompt_hash="a-totally-different-hash")

    structured_request = _request(response_schema=DummySchema)
    key_before = compute_cache_key("anthropic", structured_request)

    monkeypatch.setattr(cache_module, "SCHEMA_REPAIR_PROMPT", changed)
    key_after = compute_cache_key("anthropic", structured_request)

    assert key_before != key_after


def test_repair_prompt_hash_does_not_affect_unstructured_request_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A free-text (non-structured) request can never trigger schema repair,
    so changing the repair template must NOT needlessly invalidate its
    cache."""
    import research_intel.llm.cache as cache_module

    original = cache_module.SCHEMA_REPAIR_PROMPT
    changed = dataclasses.replace(original, prompt_hash="a-totally-different-hash")

    unstructured_request = _request(response_schema=None)
    key_before = compute_cache_key("anthropic", unstructured_request)

    monkeypatch.setattr(cache_module, "SCHEMA_REPAIR_PROMPT", changed)
    key_after = compute_cache_key("anthropic", unstructured_request)

    assert key_before == key_after


def test_structured_wrapper_hash_change_invalidates_structured_request_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_intel.llm.cache as cache_module

    original = cache_module.STRUCTURED_OUTPUT_PROMPT
    changed = dataclasses.replace(original, prompt_hash="changed-structured-wrapper")
    request = _request(response_schema=DummySchema)

    key_before = compute_cache_key("anthropic", request)
    monkeypatch.setattr(cache_module, "STRUCTURED_OUTPUT_PROMPT", changed)
    key_after = compute_cache_key("anthropic", request)

    assert key_before != key_after
