"""Shared application service used by the CLI and local web interface."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from dotenv import load_dotenv
from sqlalchemy.orm import Session, sessionmaker

from research_intel import db
from research_intel.config import Settings, load_settings, resolve_workspace_paths
from research_intel.llm.anthropic_provider import AnthropicProvider
from research_intel.llm.budget import BudgetedProvider
from research_intel.llm.cache import CachedProvider
from research_intel.models.enums import RunKind, RunStatus
from research_intel.models.run import Run
from research_intel.radar.runner import RunOutcome, run_profile
from research_intel.resources import prompts_root
from research_intel.sources.arxiv import ArxivAdapter
from research_intel.sources.base import AdapterRegistry
from research_intel.sources.openalex import OpenAlexAdapter
from research_intel.workspace import WorkspacePaths


@dataclass(frozen=True)
class RuntimeContext:
    workspace: WorkspacePaths
    settings: Settings
    session_factory: sessionmaker[Session]


def config_hash(settings: Settings) -> str:
    canonical = json.dumps(settings.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_runtime(workspace: WorkspacePaths) -> RuntimeContext:
    load_dotenv(workspace.env_file, override=False)
    configured = os.environ.get("SCHOLADAR_CONFIG") or os.environ.get("RESEARCH_INTEL_CONFIG")
    config_path = workspace.resolve_user_path(configured) if configured else workspace.config_file
    settings = resolve_workspace_paths(load_settings(config_path), workspace.root)
    engine = db.init_engine(settings.database.resolve_url())
    return RuntimeContext(workspace, settings, db.sessionmaker_for(engine))


def build_llm_provider(settings: Settings, session_factory: sessionmaker[Session]):
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    price_table = {
        model: {"input": entry.input, "output": entry.output}
        for model, entry in settings.pricing.anthropic.items()
    }
    anthropic = AnthropicProvider(api_key=api_key, price_table=price_table)
    budgeted = BudgetedProvider(
        anthropic,
        session_factory,
        max_daily_cost_eur=settings.limits.max_daily_llm_cost_eur,
        max_monthly_cost_eur=settings.limits.max_monthly_llm_cost_eur,
        timezone_name=settings.system.timezone,
        frontier_models=frozenset({settings.models.strong.model}),
        max_frontier_calls_per_day=settings.limits.max_frontier_calls_per_day,
    )
    return CachedProvider(budgeted, session_factory)


def build_adapters(settings: Settings) -> AdapterRegistry:
    adapters: AdapterRegistry = {}
    if settings.sources.openalex.enabled:
        adapters["openalex"] = OpenAlexAdapter(mailto=settings.sources.openalex.mailto or "")
    if settings.sources.arxiv.enabled:
        adapters["arxiv"] = ArxivAdapter()
    return adapters


def start_run(context: RuntimeContext, profile_slug: str) -> int:
    with context.session_factory() as session:
        run = Run(
            kind=RunKind.DAILY.value,
            config_hash=config_hash(context.settings),
            status=RunStatus.RUNNING.value,
            stats={"profile_slug": profile_slug, "stage": "starting"},
        )
        session.add(run)
        session.commit()
        return run.id


def update_run_progress(
    session_factory: sessionmaker[Session], run_id: int, stage: str, values: Mapping[str, object]
) -> None:
    with session_factory() as session:
        run = session.get(Run, run_id)
        if run is None or run.status != RunStatus.RUNNING.value:
            return
        stats = dict(run.stats or {})
        stats.update(values)
        stats["stage"] = stage
        run.stats = stats
        session.commit()


def finish_run(
    session_factory: sessionmaker[Session],
    run_id: int,
    outcome: RunOutcome | None,
    error: str | None,
) -> None:
    with session_factory() as session:
        run = session.get(Run, run_id)
        if run is None:
            return
        stats = dict(run.stats or {})
        if outcome is not None:
            stats.update(asdict(outcome))
            stats["stage"] = "completed"
        elif error:
            stats["stage"] = "failed"
        run.stats = stats
        run.error = error
        run.finished_at = datetime.now(UTC)
        run.status = RunStatus.COMPLETED.value if error is None else RunStatus.INCOMPLETE.value
        session.commit()


async def execute_profile_run(context: RuntimeContext, profile_slug: str, run_id: int) -> RunOutcome:
    profile_path = context.workspace.profile_path(profile_slug)
    if not profile_path.is_file():
        raise FileNotFoundError(f"profile not found: {profile_path}")
    provider = build_llm_provider(context.settings, context.session_factory)
    adapters = build_adapters(context.settings)
    try:
        return await run_profile(
            context.session_factory,
            provider,
            context.settings,
            adapters,
            profile_path,
            prompts_root(),
            run_id,
            progress=lambda stage, values: update_run_progress(
                context.session_factory, run_id, stage, values
            ),
        )
    finally:
        for adapter in adapters.values():
            await adapter.aclose()
