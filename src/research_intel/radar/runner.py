"""The `scholadar run --profile <slug>` operating loop (BACKLOG.md P0,
docs/ARCHITECTURE.md "Target operating loop"). Orchestrates the existing
ingestion, radar, idea, and brief components behind one command; adds no new
analysis logic of its own.

Checkpoint discipline: the profile checkpoint is advanced in the LAST step,
after the report is written. Any exception raised before that point —
including `BudgetExhausted` — propagates to the caller with the previous
checkpoint untouched, so a failed or budget-exhausted run is always safely
retryable (BACKLOG.md P0 "Incremental discovery").
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from importlib.resources.abc import Traversable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from research_intel.config import Settings
from research_intel.ingest.manifest import load_manifest, resolve_manifest_paper_ids
from research_intel.ingest.pipeline import ingest_record
from research_intel.llm.base import LLMProvider
from research_intel.log import get_logger
from research_intel.models.paper import Paper, PaperSource
from research_intel.models.radar import PaperFeedback, ProfileCheckpoint, ProfileReferencePaper
from research_intel.radar.discovery import (
    FeedbackDiscoverySignals,
    load_feedback_discovery_signals,
    plan_discovery_queries,
    rank_candidate_ids,
)
from research_intel.radar.ideas import generate_ideas
from research_intel.radar.pipeline import run_radar_for_paper
from research_intel.radar.profiles import (
    ResearchProfileDefinition,
    current_profile_version,
    load_profile,
    upsert_profile,
)
from research_intel.radar.report import render_run_report
from research_intel.sources.base import AdapterRegistry, SourceQuery

logger = get_logger(component="radar.runner")
_SECONDARY_SOURCES = frozenset({"arxiv"})


@dataclass(frozen=True)
class RunOutcome:
    profile_slug: str
    reference_papers: int
    reference_unresolved: int
    discovered_records: int
    newly_ingested_papers: int
    feedback_discovery_queries: int
    candidates_analyzed: int
    new_relevant_papers: int
    ideas_generated: int
    source_warnings: tuple[str, ...]
    report_path: str


@dataclass(frozen=True)
class DiscoveryOutcome:
    fetched: int
    newly_ingested: int
    candidate_ids: set[int]
    feedback_queries: int
    source_warnings: tuple[str, ...]


def _plan_discovery_queries(
    terms: list[str],
    signals: FeedbackDiscoverySignals,
    since_date: date,
    max_queries_per_source: int,
    max_feedback_queries_per_source: int,
    limit_per_source: int,
) -> list[SourceQuery]:
    """Build independent one-term queries under one source-level cap.

    Adapters combine the topics within a SourceQuery. In particular, arXiv
    uses AND, so passing every profile keyword at once makes a realistic
    profile effectively unsearchable.
    """
    return plan_discovery_queries(
        terms,
        signals,
        since_date,
        max_queries_per_source,
        max_feedback_queries_per_source,
        limit_per_source,
    )


async def _sync_reference_manifest(
    session_factory: sessionmaker[Session],
    adapters: AdapterRegistry,
    manifest_path: str,
    run_id: int,
    profile_id: int,
) -> tuple[set[int], int, tuple[str, ...]]:
    manifest = load_manifest(manifest_path)
    source_warnings: set[str] = set()
    for source_name in ("openalex", "arxiv"):
        ids = sorted(
            {ref.id for entry in manifest.papers for ref in entry.sources if ref.source == source_name}
        )
        if not ids:
            continue
        adapter = adapters.get(source_name)
        if adapter is None:
            continue
        try:
            async for raw in adapter.fetch_by_ids(ids):
                ingest_record(session_factory, adapter, raw, run_id, adapters)
        except Exception as exc:  # noqa: BLE001 - secondary source may degrade
            if source_name not in _SECONDARY_SOURCES or "openalex" not in adapters:
                raise
            source_warnings.add(source_name)
            logger.warning(
                "secondary_source_reference_sync_failed",
                source=source_name,
                run_id=run_id,
                error=str(exc),
            )

    with session_factory() as session:
        paper_ids = resolve_manifest_paper_ids(session, manifest)
        unresolved = len(manifest.papers) - len(paper_ids)
        existing = set(
            session.execute(
                select(ProfileReferencePaper.paper_id).where(
                    ProfileReferencePaper.profile_id == profile_id
                )
            ).scalars()
        )
        for paper_id in paper_ids - existing:
            session.add(ProfileReferencePaper(profile_id=profile_id, paper_id=paper_id))
        session.commit()
    return paper_ids, unresolved, tuple(sorted(source_warnings))


async def _discover(
    session_factory: sessionmaker[Session],
    adapters: AdapterRegistry,
    terms: list[str],
    signals: FeedbackDiscoverySignals,
    since_date: date,
    max_queries_per_source: int,
    max_feedback_queries_per_source: int,
    limit_per_source: int,
    run_id: int,
) -> DiscoveryOutcome:
    queries = _plan_discovery_queries(
        terms,
        signals,
        since_date,
        max_queries_per_source,
        max_feedback_queries_per_source,
        limit_per_source,
    )
    fetched = 0
    newly_ingested = 0
    candidate_ids: set[int] = set()
    source_warnings: set[str] = set()
    feedback_queries_attempted = 0
    for adapter in adapters.values():
        seen_source_records: set[tuple[str, str]] = set()
        try:
            for query in queries:
                if query.origin == "feedback":
                    feedback_queries_attempted += 1
                async for raw in adapter.search(query):
                    record_key = (raw.source, raw.source_native_id)
                    if record_key in seen_source_records:
                        continue
                    seen_source_records.add(record_key)
                    fetched += 1
                    outcome = ingest_record(session_factory, adapter, raw, run_id, adapters)
                    if outcome.status == "normalized":
                        newly_ingested += 1
                    with session_factory() as session:
                        paper_id = session.execute(
                            select(PaperSource.paper_id).where(
                                PaperSource.source == raw.source,
                                PaperSource.source_native_id == raw.source_native_id,
                            )
                        ).scalar_one_or_none()
                    if paper_id is not None:
                        candidate_ids.add(paper_id)
        except Exception as exc:  # noqa: BLE001 - secondary source may degrade
            if adapter.name not in _SECONDARY_SOURCES or "openalex" not in adapters:
                raise
            source_warnings.add(adapter.name)
            logger.warning(
                "secondary_source_discovery_failed",
                source=adapter.name,
                run_id=run_id,
                error=str(exc),
            )
    return DiscoveryOutcome(
        fetched=fetched,
        newly_ingested=newly_ingested,
        candidate_ids=candidate_ids,
        feedback_queries=feedback_queries_attempted,
        source_warnings=tuple(sorted(source_warnings)),
    )


async def run_profile(
    session_factory: sessionmaker[Session],
    provider: LLMProvider,
    settings: Settings,
    adapters: AdapterRegistry,
    profile_path: str | Path,
    prompts_dir: str | Path | Traversable,
    run_id: int,
    progress: Callable[[str, Mapping[str, object]], None] | None = None,
) -> RunOutcome:
    profile_path = Path(profile_path).resolve()
    definition: ResearchProfileDefinition = load_profile(profile_path)
    if definition.reference_manifest:
        manifest_path = Path(definition.reference_manifest).expanduser()
        if not manifest_path.is_absolute():
            # profiles/<slug>.yaml and manifests/ live as siblings in a workspace.
            manifest_path = profile_path.parent.parent / manifest_path
        definition = definition.model_copy(update={"reference_manifest": str(manifest_path.resolve())})
    with session_factory() as session:
        profile, _version, _created = upsert_profile(session, definition)
        session.commit()
        profile_id = profile.id
        slug = profile.slug
    if progress:
        progress("references", {"profile_slug": slug})

    reference_paper_ids: set[int] = set()
    reference_unresolved = 0
    source_warnings: set[str] = set()
    if definition.reference_manifest:
        reference_paper_ids, reference_unresolved, sync_warnings = await _sync_reference_manifest(
            session_factory, adapters, definition.reference_manifest, run_id, profile_id
        )
        source_warnings.update(sync_warnings)
    if progress:
        progress(
            "discovery",
            {"reference_papers": len(reference_paper_ids), "reference_unresolved": reference_unresolved},
        )

    with session_factory() as session:
        checkpoint = session.get(ProfileCheckpoint, profile_id)
        _profile, profile_version = current_profile_version(session, slug)
        keywords = list(profile_version.keywords) or list(profile_version.domains)
        feedback_signals = load_feedback_discovery_signals(session, profile_id)

    if checkpoint is not None:
        since_date = checkpoint.last_success_at.date()
    else:
        since_date = date.today() - timedelta(days=settings.radar.discovery_initial_lookback_days)

    discovery = await _discover(
        session_factory,
        adapters,
        keywords,
        feedback_signals,
        since_date,
        settings.radar.discovery_max_queries_per_source,
        settings.radar.discovery_max_feedback_queries_per_source,
        settings.radar.discovery_max_results_per_source,
        run_id,
    )
    source_warnings.update(discovery.source_warnings)

    with session_factory() as session:
        resolved_paper_ids = set(
            session.execute(
                select(PaperFeedback.paper_id).where(PaperFeedback.profile_id == profile_id)
            ).scalars()
        )
        candidates = rank_candidate_ids(
            session,
            (reference_paper_ids | discovery.candidate_ids) - resolved_paper_ids,
            feedback_signals,
        )
    if progress:
        progress(
            "analysis",
            {
                "discovered_records": discovery.fetched,
                "newly_ingested_papers": discovery.newly_ingested,
                "candidates_total": len(candidates),
                "candidates_done": 0,
            },
        )
    new_relevant_paper_ids: set[int] = set()
    for candidate_index, paper_id in enumerate(candidates, start=1):
        with session_factory() as session:
            bound_profile, bound_version = current_profile_version(session, slug)
            paper = session.get(Paper, paper_id)
            assert paper is not None
            outcome = await run_radar_for_paper(
                session,
                provider,
                settings.models.cheap.model,
                paper,
                bound_profile,
                bound_version,
                run_id,
                prompts_dir,
                settings.radar,
            )
            session.commit()
        if (
            outcome.assessment_created
            and outcome.relevance in ("direct", "adjacent")
            and paper_id not in reference_paper_ids
        ):
            new_relevant_paper_ids.add(paper_id)
        if progress:
            progress(
                "analysis",
                {
                    "candidates_total": len(candidates),
                    "candidates_done": candidate_index,
                    "new_relevant_papers": len(new_relevant_paper_ids),
                },
            )

    ideas_generated = 0
    if new_relevant_paper_ids:
        if progress:
            progress("ideas", {"new_relevant_papers": len(new_relevant_paper_ids)})
        with session_factory() as session:
            bound_profile, bound_version = current_profile_version(session, slug)
            idea_outcome = await generate_ideas(
                session,
                provider,
                settings.models.strong.model,
                bound_profile,
                bound_version,
                run_id,
                prompts_dir,
                settings.radar,
            )
            session.commit()
        ideas_generated = len(idea_outcome.idea_ids)

    if progress:
        progress("report", {"ideas_generated": ideas_generated})

    with session_factory() as session:
        bound_profile, bound_version = current_profile_version(session, slug)
        markdown = render_run_report(
            session,
            bound_profile,
            bound_version,
            run_id,
            source_warnings=tuple(sorted(source_warnings)),
            feedback_discovery_queries=discovery.feedback_queries,
        )
    report_path = Path(settings.output.base_dir) / "radar" / f"{slug}-{date.today().isoformat()}.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(markdown, encoding="utf-8")

    with session_factory() as session:
        now = datetime.now(UTC)
        existing_checkpoint = session.get(ProfileCheckpoint, profile_id)
        if existing_checkpoint is None:
            session.add(ProfileCheckpoint(profile_id=profile_id, last_success_at=now, last_run_id=run_id))
        else:
            existing_checkpoint.last_success_at = now
            existing_checkpoint.last_run_id = run_id
        session.commit()

    if progress:
        progress("completed", {"report_path": str(report_path.resolve())})

    return RunOutcome(
        profile_slug=slug,
        reference_papers=len(reference_paper_ids),
        reference_unresolved=reference_unresolved,
        discovered_records=discovery.fetched,
        newly_ingested_papers=discovery.newly_ingested,
        feedback_discovery_queries=discovery.feedback_queries,
        candidates_analyzed=len(candidates),
        new_relevant_papers=len(new_relevant_paper_ids),
        ideas_generated=ideas_generated,
        source_warnings=tuple(sorted(source_warnings)),
        report_path=str(report_path.resolve()),
    )
