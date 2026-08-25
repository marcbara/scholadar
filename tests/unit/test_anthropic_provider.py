"""AnthropicProvider attempt preservation and transport behavior.

Tests monkeypatch `_call`, the seam between SDK response details and the
provider behavior under test.
"""

from __future__ import annotations

import json

import httpx
import pytest
from anthropic import APIConnectionError, APIStatusError, BadRequestError, RateLimitError
from pydantic import BaseModel

from research_intel.llm.anthropic_provider import AnthropicProvider, _is_retryable_anthropic_error
from research_intel.llm.base import LLMAttemptFailure, LLMRequest


def _status_error(status_code: int) -> APIStatusError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(status_code, request=request)
    return APIStatusError("boom", response=response, body=None)


@pytest.mark.parametrize("status_code", [500, 502, 503, 529])
def test_5xx_status_errors_are_retryable(status_code: int) -> None:
    assert _is_retryable_anthropic_error(_status_error(status_code)) is True


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 422])
def test_permanent_4xx_status_errors_are_not_retryable(status_code: int) -> None:
    # Permanent client errors must not consume retries or extra budget.
    assert _is_retryable_anthropic_error(_status_error(status_code)) is False


def test_connection_and_rate_limit_errors_are_retryable() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    assert _is_retryable_anthropic_error(APIConnectionError(request=request)) is True
    rate_limit_error = RateLimitError(
        "boom", response=httpx.Response(429, request=request), body=None
    )
    assert _is_retryable_anthropic_error(rate_limit_error) is True


class Answer(BaseModel):
    value: str


def _request(**overrides: object) -> LLMRequest:
    defaults = dict(
        model="claude-x",
        system_prompt="sys",
        user_prompt="user",
        temperature=0.0,
        max_tokens=100,
        response_schema=Answer,
        prompt_id="p",
        prompt_version="v1",
        prompt_hash="hash123",
        stage="test",
        run_id=None,
    )
    defaults.update(overrides)
    return LLMRequest(**defaults)


@pytest.fixture
def provider() -> AnthropicProvider:
    return AnthropicProvider(api_key="test-key", price_table={"claude-x": {"input": 1.0, "output": 1.0}})


async def test_repair_transport_failure_preserves_first_attempts_cost(
    provider: AnthropicProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def fake_call(self: AnthropicProvider, request: LLMRequest, user_prompt: str) -> dict:
        calls.append(user_prompt)
        if len(calls) == 1:
            return {
                "text": "not valid json",
                "input_tokens": 10,
                "output_tokens": 5,
                "provider_response_id": "resp-1",
                "stop_reason": "end_turn",
            }
        raise ConnectionError("simulated network failure during repair")

    monkeypatch.setattr(AnthropicProvider, "_call", fake_call)

    with pytest.raises(LLMAttemptFailure) as exc_info:
        await provider.generate(_request())

    err = exc_info.value
    assert len(calls) == 2  # both the first attempt AND the repair attempt were made
    assert err.input_tokens == 10
    assert err.output_tokens == 5
    assert err.cost_eur == pytest.approx((10 / 1_000_000) + (5 / 1_000_000))
    assert len(err.attempts) == 1
    assert err.attempts[0]["outcome"] == "schema_invalid"
    assert err.attempts[0]["text"] == "not valid json"


async def test_successful_repair_still_works(
    provider: AnthropicProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def fake_call(self: AnthropicProvider, request: LLMRequest, user_prompt: str) -> dict:
        calls.append(user_prompt)
        if len(calls) == 1:
            return {
                "text": "not valid json",
                "input_tokens": 10,
                "output_tokens": 5,
                "provider_response_id": "r1",
                "stop_reason": "end_turn",
            }
        return {
            "text": '{"value": "fixed"}',
            "input_tokens": 12,
            "output_tokens": 6,
            "provider_response_id": "r2",
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(AnthropicProvider, "_call", fake_call)

    response = await provider.generate(_request())
    assert response.status == "repaired"
    assert response.parsed.value == "fixed"
    assert response.input_tokens == 22
    assert response.output_tokens == 11
    assert len(response.attempts) == 2
    assert response.attempts[0]["outcome"] == "schema_invalid"
    assert response.attempts[1]["outcome"] == "repaired"
    assert "Required output contract:" in calls[0]
    assert '"value"' in calls[0]
    assert "JSON Schema:" in calls[1]
    assert "validation error" in calls[1]


async def test_structured_call_receives_exact_json_schema(
    provider: AnthropicProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []

    async def fake_call(self: AnthropicProvider, request: LLMRequest, user_prompt: str) -> dict:
        prompts.append(user_prompt)
        return {
            "text": '{"value": "valid"}',
            "input_tokens": 10,
            "output_tokens": 5,
            "provider_response_id": "schema-1",
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(AnthropicProvider, "_call", fake_call)

    response = await provider.generate(_request(user_prompt="Original task"))

    assert response.status == "ok"
    assert len(prompts) == 1
    assert "Original task" in prompts[0]
    expected_schema = json.dumps(
        Answer.model_json_schema(), ensure_ascii=False, sort_keys=True, indent=2
    )
    assert expected_schema in prompts[0]


async def test_whole_markdown_json_fence_is_accepted_without_repair(
    provider: AnthropicProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def fake_call(self: AnthropicProvider, request: LLMRequest, user_prompt: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "text": '```json\n{"value": "fenced but valid"}\n```',
            "input_tokens": 10,
            "output_tokens": 5,
            "provider_response_id": "fenced-1",
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(AnthropicProvider, "_call", fake_call)

    response = await provider.generate(_request())

    assert response.status == "ok"
    assert response.parsed.value == "fenced but valid"
    assert calls == 1


async def test_literal_newline_inside_json_string_is_accepted_without_repair(
    provider: AnthropicProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some model responses contain a raw newline inside an otherwise valid
    JSON string. Accept that transport defect, but still validate the parsed
    value against the exact response schema.
    """
    calls = 0

    async def fake_call(self: AnthropicProvider, request: LLMRequest, user_prompt: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "text": '{"value": "line one\nline two"}',
            "input_tokens": 10,
            "output_tokens": 5,
            "provider_response_id": "control-char-1",
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(AnthropicProvider, "_call", fake_call)

    response = await provider.generate(_request())

    assert response.status == "ok"
    assert response.parsed.value == "line one\nline two"
    assert calls == 1


async def test_prose_around_json_is_not_silently_extracted(
    provider: AnthropicProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def fake_call(self: AnthropicProvider, request: LLMRequest, user_prompt: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "text": 'Here is the result: {"value": "not strict"}',
            "input_tokens": 10,
            "output_tokens": 5,
            "provider_response_id": f"prose-{calls}",
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(AnthropicProvider, "_call", fake_call)

    response = await provider.generate(_request())

    assert response.status == "failed"
    assert response.parsed is None
    assert calls == 2


def _bad_request_error(message: str) -> BadRequestError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(400, request=request)
    return BadRequestError(message, response=response, body=None)


class _FakeContentBlock:
    type = "text"
    text = "hello"


class _FakeUsage:
    input_tokens = 10
    output_tokens = 5


class _FakeAnthropicResponse:
    content = [_FakeContentBlock()]
    usage = _FakeUsage()
    id = "resp-1"
    stop_reason = "end_turn"


async def test_call_retries_without_temperature_when_deprecated_for_model(
    provider: AnthropicProvider,
) -> None:
    # Some newer models (e.g. claude-sonnet-5) reject `temperature` outright
    # rather than silently ignoring it — this is the exact 400 message
    # returned by the real API.
    request = _request(model="claude-new-model", temperature=0.0)
    calls: list[dict] = []

    async def fake_create(**kwargs: object) -> _FakeAnthropicResponse:
        calls.append(kwargs)
        if len(calls) == 1:
            raise _bad_request_error("`temperature` is deprecated for this model.")
        return _FakeAnthropicResponse()

    provider._client.messages.create = fake_create  # type: ignore[method-assign]

    result = await provider._call(request, request.user_prompt)

    assert result["text"] == "hello"
    assert len(calls) == 2
    assert "temperature" in calls[0]
    assert "temperature" not in calls[1]

    # A second call for the SAME model should skip temperature from the start.
    await provider._call(request, request.user_prompt)
    assert "temperature" not in calls[2]


async def test_call_reraises_unrelated_bad_request_errors(provider: AnthropicProvider) -> None:
    request = _request(model="claude-x", temperature=0.0)

    async def fake_create(**kwargs: object) -> _FakeAnthropicResponse:
        raise _bad_request_error("some unrelated validation error")

    provider._client.messages.create = fake_create  # type: ignore[method-assign]

    with pytest.raises(BadRequestError):
        await provider._call(request, request.user_prompt)
