"""Budget enforcement for daily/monthly cost and strong-model call caps."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from research_intel.llm.base import BudgetExhausted, LLMProvider, LLMRequest, LLMResponse
from research_intel.models.llm_call import LLMCall


class BudgetedProvider:
    def __init__(
        self,
        inner: LLMProvider,
        session_factory: sessionmaker[Session],
        max_daily_cost_eur: float,
        max_monthly_cost_eur: float,
        timezone_name: str = "UTC",
        frontier_models: frozenset[str] = frozenset(),
        max_frontier_calls_per_day: int | None = None,
    ) -> None:
        self._inner = inner
        self._session_factory = session_factory
        self._max_daily = Decimal(str(max_daily_cost_eur))
        self._max_monthly = Decimal(str(max_monthly_cost_eur))
        self._tz = ZoneInfo(timezone_name)
        # Frontier-call cap enforcement is keyed by model, not provider, so
        # cheap calls on the same provider do not consume the allowance.
        # Pass the configured strong-tier model name(s) here — e.g.
        # frozenset({"claude-sonnet-5"}) — not just a bool.
        self._frontier_models = frontier_models
        self._max_frontier_calls_per_day = max_frontier_calls_per_day
        self.name = inner.name

    def _day_bounds(self) -> tuple[datetime, datetime]:
        now_local = datetime.now(self._tz)
        day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = day_start.replace(day=1)
        return day_start, month_start

    def _spent_since(self, since: datetime) -> Decimal:
        # Every attempt with a recorded cost counts, regardless of outcome;
        # a repeatedly failing call still consumes
        # tokens and money; only 'cache_hit' rows are guaranteed zero-cost by
        # construction, so excluding them changes nothing but documents intent.
        with self._session_factory() as session:
            total = session.execute(
                select(func.coalesce(func.sum(LLMCall.cost_eur), 0)).where(
                    LLMCall.created_at >= since,
                    LLMCall.status != "cache_hit",
                )
            ).scalar_one()
        return Decimal(str(total))

    def _frontier_calls_since(self, since: datetime) -> int:
        with self._session_factory() as session:
            return session.execute(
                select(func.count())
                .select_from(LLMCall)
                .where(
                    LLMCall.created_at >= since,
                    LLMCall.provider == self._inner.name,
                    LLMCall.model.in_(self._frontier_models),
                    LLMCall.status != "cache_hit",
                )
            ).scalar_one()

    def _check_budget(self, model: str) -> None:
        day_start, month_start = self._day_bounds()

        spent_today = self._spent_since(day_start)
        if spent_today >= self._max_daily:
            raise BudgetExhausted(
                f"Daily LLM budget exhausted: {spent_today} EUR >= {self._max_daily} EUR cap"
            )

        spent_month = self._spent_since(month_start)
        if spent_month >= self._max_monthly:
            raise BudgetExhausted(
                f"Monthly LLM budget exhausted: {spent_month} EUR >= {self._max_monthly} EUR cap"
            )

        if (
            model in self._frontier_models
            and self._max_frontier_calls_per_day is not None
        ):
            frontier_calls = self._frontier_calls_since(day_start)
            if frontier_calls >= self._max_frontier_calls_per_day:
                raise BudgetExhausted(
                    f"Frontier-model call cap reached: {frontier_calls} >= "
                    f"{self._max_frontier_calls_per_day} calls today"
                )

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self._check_budget(request.model)
        return await self._inner.generate(request)
