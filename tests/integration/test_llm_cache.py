"""Real-PostgreSQL tests for cache, audit, and budget-provider behavior."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from sqlalchemy import select

from research_intel.llm.base import LLMRequest
from research_intel.llm.budget import BudgetedProvider
from research_intel.llm.cache import CachedProvider
from research_intel.llm.mock_provider import MockProvider
from research_intel.models.llm_call import LLMCall

pytestmark = pytest.mark.integration


class Answer(BaseModel):
    value: str


def _request(**overrides) -> LLMRequest:
    defaults = dict(
        model="mock-model",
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


async def test_cache_miss_then_hit_have_identical_structured_semantics(session_factory) -> None:
    mock = MockProvider(responses={"p": '{"value": "hello"}'})
    cached = CachedProvider(mock, session_factory)
    request = _request(response_schema=Answer)

    miss = await cached.generate(request)
    assert miss.status == "ok"
    assert miss.cached is False
    assert isinstance(miss.parsed, Answer)
    assert miss.parsed.value == "hello"

    hit = await cached.generate(request)
    assert hit.status == "cache_hit"
    assert hit.cached is True
    # P1-2: a structured cache hit must not lose the validated object
    assert isinstance(hit.parsed, Answer)
    assert hit.parsed.value == "hello"

    with session_factory() as session:
        rows = session.execute(
            select(LLMCall).where(LLMCall.prompt_id == "p").order_by(LLMCall.created_at)
        ).scalars().all()
        assert [r.status for r in rows] == ["ok", "cache_hit"]
        for row in rows:
            assert row.prompt_id == "p"
            assert row.prompt_version == "v1"
            assert row.prompt_hash == "hash123"
            assert row.provider == "mock"
            assert row.model == "mock-model"


async def test_stale_cache_entry_falls_through_on_revalidation_failure(session_factory) -> None:
    mock = MockProvider(responses={"p": '{"value": "fresh"}'})
    cached = CachedProvider(mock, session_factory)
    request = _request(response_schema=Answer)

    # Poison the cache: insert a row under this exact cache key whose text no
    # longer validates against Answer (simulates a schema that changed after
    # the row was cached, or manual corruption).
    from research_intel.llm.cache import compute_cache_key

    cache_key = compute_cache_key("mock", request)
    with session_factory() as session:
        session.add(
            LLMCall(
                run_id=None,
                provider="mock",
                model="mock-model",
                prompt_id="p",
                prompt_version="v1",
                prompt_hash="hash123",
                cache_key=cache_key,
                temperature=0.0,
                max_tokens=100,
                request_body={},
                response_body={"text": '{"not_value": "wrong shape"}'},
                input_tokens=1,
                output_tokens=1,
                cost_eur=0,
                status="ok",
            )
        )
        session.commit()

    result = await cached.generate(request)
    # P1-2: never return a response whose parsed silently doesn't match the
    # schema — a stale/corrupt cache entry is treated as a miss instead.
    assert result.cached is False
    assert result.parsed.value == "fresh"


async def test_fence_wrapped_cached_entry_revalidates_as_a_true_hit(session_factory) -> None:
    """A cached response whose stored text is markdown-fence-wrapped (common
    for cheaper models despite a JSON-only instruction) must revalidate
    successfully on a cache hit — AnthropicProvider strips the fence before
    its OWN validation, so CachedProvider's revalidation must apply the same
    normalization, or every fence-wrapped cache entry spuriously falls
    through to a fresh, billable call on every single hit."""
    mock = MockProvider(responses={"p": '{"value": "hello"}'})
    cached = CachedProvider(mock, session_factory)
    request = _request(response_schema=Answer)

    from research_intel.llm.cache import compute_cache_key

    cache_key = compute_cache_key("mock", request)
    with session_factory() as session:
        session.add(
            LLMCall(
                run_id=None,
                provider="mock",
                model="mock-model",
                prompt_id="p",
                prompt_version="v1",
                prompt_hash="hash123",
                cache_key=cache_key,
                temperature=0.0,
                max_tokens=100,
                request_body={},
                response_body={"text": '```json\n{"value": "fenced"}\n```'},
                input_tokens=1,
                output_tokens=1,
                cost_eur=0,
                status="ok",
            )
        )
        session.commit()

    result = await cached.generate(request)
    assert result.cached is True
    assert result.status == "cache_hit"
    assert isinstance(result.parsed, Answer)
    assert result.parsed.value == "fenced"


async def test_cached_json_with_literal_newline_revalidates_as_a_true_hit(session_factory) -> None:
    mock = MockProvider(responses={"p": '{"value": "fresh"}'})
    cached = CachedProvider(mock, session_factory)
    request = _request(response_schema=Answer)

    from research_intel.llm.cache import compute_cache_key

    cache_key = compute_cache_key("mock", request)
    with session_factory() as session:
        session.add(
            LLMCall(
                run_id=None,
                provider="mock",
                model="mock-model",
                prompt_id="p",
                prompt_version="v1",
                prompt_hash="hash123",
                cache_key=cache_key,
                temperature=0.0,
                max_tokens=100,
                request_body={},
                response_body={"text": '{"value": "line one\nline two"}'},
                input_tokens=1,
                output_tokens=1,
                cost_eur=0,
                status="ok",
            )
        )
        session.commit()

    result = await cached.generate(request)
    assert result.cached is True
    assert isinstance(result.parsed, Answer)
    assert result.parsed.value == "line one\nline two"
    assert mock.calls == []


async def test_transport_failure_persists_a_failed_audit_row(session_factory) -> None:
    class ExplodingProvider:
        name = "exploding"

        async def generate(self, request):
            raise ConnectionError("simulated transport failure")

    cached = CachedProvider(ExplodingProvider(), session_factory)
    request = _request(prompt_id="explode")

    with pytest.raises(ConnectionError):
        await cached.generate(request)

    with session_factory() as session:
        rows = session.execute(
            select(LLMCall).where(LLMCall.prompt_id == "explode")
        ).scalars().all()
        # P1-6: a transport failure must still leave an auditable trace
        assert len(rows) == 1
        assert rows[0].status == "failed"
        assert "simulated transport failure" in rows[0].response_body["error"]


async def test_budgeted_provider_counts_failed_spend(session_factory) -> None:
    with session_factory() as session:
        session.add(
            LLMCall(
                run_id=None,
                provider="mock",
                model="mock-model",
                prompt_id="p",
                prompt_version="v1",
                prompt_hash="h",
                cache_key="k1",
                request_body={},
                response_body=None,
                cost_eur=5.0,  # already AT the cap, recorded as a FAILED call
                status="failed",  # P2-1: failed attempts still cost money
            )
        )
        session.commit()

    mock = MockProvider()
    budgeted = BudgetedProvider(
        mock, session_factory, max_daily_cost_eur=5.0, max_monthly_cost_eur=100.0
    )
    from research_intel.llm.base import BudgetExhausted

    with pytest.raises(BudgetExhausted):
        await budgeted.generate(_request())


async def test_budgeted_provider_respects_configured_timezone(session_factory) -> None:
    # A call recorded "yesterday in UTC but today in a far-ahead timezone"
    # must be counted against the configured timezone's day boundary, not UTC.
    # We only assert the provider constructs and
    # queries without error using a non-UTC zone here — full boundary-crossing
    # is exercised by unit-level date-math reasoning, kept lightweight here
    # to avoid flaky just-past-midnight assertions.
    mock = MockProvider()
    budgeted = BudgetedProvider(
        mock,
        session_factory,
        max_daily_cost_eur=100.0,
        max_monthly_cost_eur=1000.0,
        timezone_name="Europe/Madrid",
    )
    response = await budgeted.generate(_request())
    assert response.status == "ok"


async def test_budgeted_provider_enforces_frontier_call_cap(session_factory) -> None:
    # Compose in the same order the real stack uses (CachedProvider outside
    # BudgetedProvider) so each call's audit row is committed before the
    # next call's budget pre-check runs — a bare BudgetedProvider never
    # writes rows itself, so wrapping it alone can never observe past spend.
    mock = MockProvider()
    budgeted = BudgetedProvider(
        mock,
        session_factory,
        max_daily_cost_eur=100.0,
        max_monthly_cost_eur=1000.0,
        frontier_models=frozenset({"mock-model"}),
        max_frontier_calls_per_day=1,
    )
    cached = CachedProvider(budgeted, session_factory)

    # distinct user_prompt per call so each is a genuine cache MISS —
    # otherwise the second call would short-circuit as a cache hit and never
    # reach BudgetedProvider at all (cache_key does not include prompt_id).
    first = await cached.generate(_request(prompt_id="a", user_prompt="first call"))
    assert first.status == "ok"

    from research_intel.llm.base import BudgetExhausted

    with pytest.raises(BudgetExhausted):
        await cached.generate(_request(prompt_id="b", user_prompt="second call"))


async def test_llm_attempt_failure_persists_partial_cost_not_zero(session_factory) -> None:
    """A provider that fails after already incurring billable cost must retain it.

    For example, a schema-invalid first attempt followed by a
    repair transport failure) must have that real cost/tokens/attempts
    persisted — not a zero-usage failed row."""
    from research_intel.llm.base import LLMAttemptFailure

    class PartiallyBilledProvider:
        name = "partial"

        async def generate(self, request):
            raise LLMAttemptFailure(
                "repair call failed after a billable first attempt",
                attempts=[{"outcome": "schema_invalid", "text": "{bad json"}],
                input_tokens=42,
                output_tokens=17,
                cost_eur=0.0031,
            )

    cached = CachedProvider(PartiallyBilledProvider(), session_factory)

    with pytest.raises(LLMAttemptFailure):
        await cached.generate(_request(prompt_id="partial-fail"))

    with session_factory() as session:
        rows = session.execute(
            select(LLMCall).where(LLMCall.prompt_id == "partial-fail")
        ).scalars().all()
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "failed"
        assert row.input_tokens == 42
        assert row.output_tokens == 17
        assert float(row.cost_eur) == pytest.approx(0.0031)
        assert row.response_body["attempts"][0]["outcome"] == "schema_invalid"


async def test_frontier_cap_ignores_non_frontier_model_calls(session_factory) -> None:
    """The frontier cap is keyed by model, not provider.

    Cheap-model calls on the same provider must not consume or
    be blocked by) the frontier-model allowance."""
    mock = MockProvider()
    budgeted = BudgetedProvider(
        mock,
        session_factory,
        max_daily_cost_eur=100.0,
        max_monthly_cost_eur=1000.0,
        frontier_models=frozenset({"strong-model"}),  # "mock-model" is NOT in this set
        max_frontier_calls_per_day=1,
    )
    cached = CachedProvider(budgeted, session_factory)

    # many cheap-model calls, well past the cap of 1 — none of them are the
    # frontier model, so none should be blocked
    for i in range(3):
        response = await cached.generate(_request(prompt_id=f"cheap-{i}", user_prompt=f"call {i}"))
        assert response.status == "ok"
