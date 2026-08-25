from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

import httpx
import typer
from dotenv import load_dotenv
from sqlalchemy import select, text

from research_intel import db
from research_intel.config import Settings, load_settings, resolve_workspace_paths
from research_intel.fulltext.candidates import discover_candidates
from research_intel.fulltext.extract import run_extraction
from research_intel.fulltext.fetch import fetch_fulltext_for_paper, import_manual_document, sanitize_url
from research_intel.fulltext.select import select_preferred_document
from research_intel.ingest.manifest import load_manifest, resolve_entry_paper_id, resolve_manifest_paper_ids
from research_intel.ingest.pipeline import ingest_record
from research_intel.llm.anthropic_provider import AnthropicProvider
from research_intel.llm.base import BudgetExhausted
from research_intel.llm.budget import BudgetedProvider
from research_intel.llm.cache import CachedProvider
from research_intel.log import configure_logging, get_logger
from research_intel.models.enums import (
    DocumentIdentityStatus,
    DocumentVersionKind,
    IdeaFeedbackStatus,
    IngestionStatus,
    PaperFeedbackStatus,
    RunKind,
    RunStatus,
    TextExtractionStatus,
)
from research_intel.models.fulltext import PaperDocument
from research_intel.models.paper import Paper
from research_intel.models.radar import ResearchProfile
from research_intel.models.run import Run
from research_intel.radar.brief import render_brief
from research_intel.radar.feedback import (
    pending_ideas,
    pending_papers,
    set_idea_feedback,
    set_paper_feedback,
)
from research_intel.radar.ideas import generate_ideas
from research_intel.radar.pipeline import run_radar_for_paper
from research_intel.radar.profiles import current_profile_version, load_profile, upsert_profile
from research_intel.radar.runner import run_profile
from research_intel.resources import prompts_root, resource_text
from research_intel.sources.arxiv import ArxivAdapter
from research_intel.sources.base import AdapterRegistry, RawRecord, SourceQuery
from research_intel.sources.openalex import OpenAlexAdapter
from research_intel.workspace import WorkspacePaths, discover_workspace, initialize_workspace

app = typer.Typer(add_completion=False, help="Configurable research radar")
profile_app = typer.Typer(add_completion=False, help="Manage versioned research profiles")
app.add_typer(profile_app, name="profile")

PROMPTS_DIR = prompts_root()
# Kept as an optional test seam for existing CLI integration tests. Normal
# operation always resolves profiles from the active workspace.
PROFILES_DIR: Path | None = None
_workspace_override: Path | None = None
logger = get_logger(component="cli")


@app.callback()
def main(
    workspace: Path | None = typer.Option(  # noqa: B008
        None,
        "--workspace",
        envvar="SCHOLADAR_WORKSPACE",
        help="Workspace containing .env, config, profiles, manifests, and output",
    ),
) -> None:
    """Scholadar: your field, on radar."""
    global _workspace_override
    _workspace_override = workspace.resolve() if workspace is not None else None


def _workspace() -> WorkspacePaths:
    return discover_workspace(_workspace_override)


def _bootstrap() -> Settings:
    workspace = _workspace()
    load_dotenv(workspace.env_file, override=False)
    configure_logging()
    configured = os.environ.get("SCHOLADAR_CONFIG") or os.environ.get("RESEARCH_INTEL_CONFIG")
    config_path = workspace.resolve_user_path(configured) if configured else workspace.config_file
    settings = resolve_workspace_paths(load_settings(config_path), workspace.root)
    db.init_engine(settings.database.resolve_url())
    return settings


def _config_hash(settings: Settings) -> str:
    canonical = json.dumps(settings.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_date(value: str | None, option: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter("expected YYYY-MM-DD", param_hint=option) from exc


def _start_run(session_factory, kind: str, settings: Settings) -> int:
    with session_factory() as session:
        run = Run(kind=kind, config_hash=_config_hash(settings), status=RunStatus.RUNNING.value)
        session.add(run)
        session.commit()
        return run.id


def _finish_run(session_factory, run_id: int, stats: Mapping[str, object], error: str | None) -> str:
    with session_factory() as session:
        run = session.get(Run, run_id)
        assert run is not None
        run.finished_at = datetime.now(UTC)
        run.stats = dict(stats)
        run.error = error
        run.status = RunStatus.COMPLETED.value if error is None else RunStatus.INCOMPLETE.value
        session.commit()
        return run.status


def _build_llm_provider(settings: Settings, session_factory):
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


@app.command(name="init")
def init_workspace(
    path: Path | None = typer.Argument(  # noqa: B008
        None, help="Workspace directory; defaults to ~/.scholadar"
    ),
    database_url: str | None = typer.Option(None, "--database-url", help="Existing PostgreSQL URL"),
    anthropic_api_key: str | None = typer.Option(None, "--anthropic-api-key", help="Anthropic API key"),
    openalex_mailto: str | None = typer.Option(None, "--openalex-mailto", help="Contact email for OpenAlex"),
    force: bool = typer.Option(False, "--force", help="Replace generated example files, never .env"),
) -> None:
    """Create a self-contained local workspace without touching the database."""
    import sys

    target = path or _workspace().root
    workspace = initialize_workspace(target)

    env_lines = [
        "# Local secrets. Never commit this file.",
        f"DATABASE_URL={database_url or ''}",
        f"ANTHROPIC_API_KEY={anthropic_api_key or ''}",
        "",
    ]
    if not workspace.env_file.exists():
        workspace.env_file.write_text("\n".join(env_lines), encoding="utf-8")

    config_text = resource_text("templates", "config.example.yaml")
    if openalex_mailto:
        config_text = config_text.replace("mailto: CONFIGURE_ME", f"mailto: {openalex_mailto}")
    if force or not workspace.config_file.exists():
        workspace.config_file.write_text(config_text, encoding="utf-8")

    profile_path = workspace.profiles_dir / "my-research-line.yaml"
    manifest_path = workspace.manifests_dir / "papers.example.yaml"
    compose_path = workspace.root / "compose.yaml"
    launcher_path = workspace.root / "start-scholadar.cmd"
    if force or not profile_path.exists():
        profile_path.write_text(resource_text("templates", "profile.example.yaml"), encoding="utf-8")
    if force or not manifest_path.exists():
        manifest_path.write_text(resource_text("templates", "manifest.example.yaml"), encoding="utf-8")
    if force or not compose_path.exists():
        compose_path.write_text(resource_text("templates", "compose.yaml"), encoding="utf-8")
    launcher = resource_text("templates", "start-scholadar.cmd").replace(
        "__PYTHON_EXECUTABLE__", sys.executable
    )
    # The launcher is generated, contains no user data, and must follow the
    # active installation if init is rerun from a different virtualenv.
    launcher_path.write_text(launcher, encoding="utf-8")

    typer.echo(f"Workspace ready: {workspace.root}")
    typer.echo("Next: fill .env and config/config.yaml, then run scholadar --workspace PATH doctor")


@app.command()
def doctor() -> None:
    """Check workspace, configuration, database, and API-key readiness without paid calls."""
    workspace = _workspace()
    checks: list[tuple[str, bool, str]] = []

    checks.append(("workspace", workspace.is_initialized, str(workspace.root)))
    checks.append((".env", workspace.env_file.is_file(), str(workspace.env_file)))
    checks.append(("config", workspace.config_file.is_file(), str(workspace.config_file)))
    checks.append(("profiles", workspace.profiles_dir.is_dir(), str(workspace.profiles_dir)))

    settings: Settings | None = None
    load_dotenv(workspace.env_file, override=False)
    try:
        configured = os.environ.get("SCHOLADAR_CONFIG") or os.environ.get("RESEARCH_INTEL_CONFIG")
        config_path = workspace.resolve_user_path(configured) if configured else workspace.config_file
        settings = resolve_workspace_paths(load_settings(config_path), workspace.root)
        checks.append(("config validation", True, "valid"))
    except Exception as exc:  # noqa: BLE001 - doctor reports all actionable failures
        checks.append(("config validation", False, str(exc)))

    if settings is not None:
        try:
            from importlib.resources import files

            from alembic.config import Config
            from alembic.script import ScriptDirectory

            database_url = settings.database.resolve_url()
            engine = db.init_engine(database_url)
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
            alembic_config = Config()
            alembic_config.set_main_option(
                "script_location", str(files("research_intel").joinpath("migrations"))
            )
            expected_revision = ScriptDirectory.from_config(alembic_config).get_current_head()
            checks.append(("database", True, "connected"))
            checks.append(
                (
                    "migrations",
                    revision == expected_revision,
                    revision or "not initialized",
                )
            )
        except Exception as exc:  # noqa: BLE001
            checks.append(("database", False, str(exc)))

        paid_anthropic = any(
            model.provider == "anthropic" and model.kind == "paid"
            for model in (settings.models.cheap, settings.models.strong)
        )
        key_ready = bool(os.environ.get("ANTHROPIC_API_KEY")) or not paid_anthropic
        checks.append(("Anthropic key", key_ready, "configured" if key_ready else "missing"))

    for name, ok, detail in checks:
        typer.echo(f"{'OK' if ok else 'FAIL':4}  {name}: {detail}")
    if not all(ok for _, ok, _ in checks):
        raise typer.Exit(1)


@profile_app.command("upsert")
def profile_upsert(path: str = typer.Argument(..., help="Research profile YAML")) -> None:
    definition = load_profile(path)
    _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        try:
            profile, version, created = upsert_profile(session, definition)
            session.commit()
        except Exception:
            session.rollback()
            raise
    typer.echo(
        f"profile={profile.slug} version={version.version} "
        f"status={'created' if created else 'unchanged'}"
    )


@profile_app.command("list")
def profile_list() -> None:
    _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        profiles = list(session.execute(select(ResearchProfile).order_by(ResearchProfile.slug)).scalars())
        for profile in profiles:
            _, version = current_profile_version(session, profile.slug)
            typer.echo(
                f"{profile.slug}\tversion={version.version}\tactive={str(profile.is_active).lower()}\t{profile.name}"
            )


@profile_app.command("show")
def profile_show(slug: str = typer.Argument(...)) -> None:
    _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        profile, version = current_profile_version(session, slug)
        payload = {
            "slug": profile.slug,
            "name": profile.name,
            "description": profile.description,
            "version": version.version,
            "profile_hash": version.profile_hash,
            "research_questions": version.research_questions,
            "problem_classes": version.problem_classes,
            "methods": version.methods,
            "domains": version.domains,
            "adjacent_domains": version.adjacent_domains,
            "current_hypotheses": version.current_hypotheses,
            "desired_capabilities": version.desired_capabilities,
            "keywords": version.keywords,
            "exclusions": version.exclusions,
            "practical_constraints": version.practical_constraints,
        }
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))


@app.command()
def ingest(
    query: str = typer.Option(..., help="OpenAlex search terms"),
    limit: int = typer.Option(50, min=1, help="Maximum records to ingest"),
) -> None:
    """Discover and ingest papers from OpenAlex."""
    settings = _bootstrap()
    if not settings.sources.openalex.enabled:
        raise typer.BadParameter("OpenAlex source is disabled in config")
    session_factory = db.sessionmaker_for(db.get_engine())
    run_id = _start_run(session_factory, RunKind.INGEST.value, settings)
    adapter = OpenAlexAdapter(mailto=settings.sources.openalex.mailto or "")
    counts = {"staged_only": 0, "normalized": 0, "failed": 0}

    async def _run() -> None:
        try:
            async for raw in adapter.search(SourceQuery(topics=[query], limit=limit)):
                outcome = ingest_record(session_factory, adapter, raw, run_id)
                counts[outcome.status] += 1
        finally:
            await adapter.aclose()

    error: str | None = None
    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - a run must always be finalized
        error = f"{type(exc).__name__}: {exc}"
    status = _finish_run(session_factory, run_id, counts, error)
    typer.echo(f"run_id={run_id} {counts} status={status}")
    if error:
        typer.echo(error, err=True)
        raise typer.Exit(1)


@app.command(name="ingest-manifest")
def ingest_manifest(
    manifest_path: str = typer.Argument(..., help="Manifest YAML containing paper source IDs"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Fetch and validate but do not write"),
) -> None:
    """Fetch explicit OpenAlex/arXiv identifiers and ingest them idempotently."""
    manifest = load_manifest(manifest_path)
    if not manifest.papers:
        raise typer.BadParameter("manifest contains no papers")
    settings = _bootstrap()
    openalex_ids = sorted(
        {ref.id for entry in manifest.papers for ref in entry.sources if ref.source == "openalex"}
    )
    arxiv_ids = sorted({ref.id for entry in manifest.papers for ref in entry.sources if ref.source == "arxiv"})
    adapters: AdapterRegistry = {}
    if openalex_ids:
        if not settings.sources.openalex.enabled:
            raise typer.BadParameter("manifest uses OpenAlex but the source is disabled")
        adapters["openalex"] = OpenAlexAdapter(mailto=settings.sources.openalex.mailto or "")
    if arxiv_ids:
        if not settings.sources.arxiv.enabled:
            raise typer.BadParameter("manifest uses arXiv but the source is disabled")
        adapters["arxiv"] = ArxivAdapter()

    async def _fetch() -> dict[str, dict[str, RawRecord]]:
        found: dict[str, dict[str, RawRecord]] = {source: {} for source in adapters}
        try:
            for source, ids in (("openalex", openalex_ids), ("arxiv", arxiv_ids)):
                if source in adapters:
                    async for raw in adapters[source].fetch_by_ids(ids):
                        found[source][raw.source_native_id] = raw
        finally:
            for adapter in adapters.values():
                await adapter.aclose()
        return found

    found = asyncio.run(_fetch())
    unresolved = sum(
        len(set(ids) - set(found.get(source, {})))
        for source, ids in (("openalex", openalex_ids), ("arxiv", arxiv_ids))
    )
    if dry_run:
        typer.echo(
            f"papers={len(manifest.papers)} fetched={sum(map(len, found.values()))} "
            f"unresolved={unresolved}"
        )
        raise typer.Exit(0 if unresolved == 0 else 1)

    session_factory = db.sessionmaker_for(db.get_engine())
    run_id = _start_run(session_factory, RunKind.INGEST.value, settings)
    counts = {"normalized": 0, "staged_only": 0, "failed": 0}
    for source, records in found.items():
        for raw in records.values():
            outcome = ingest_record(session_factory, adapters[source], raw, run_id, adapters)
            counts[outcome.status] += 1
    with session_factory() as session:
        resolved = [resolve_entry_paper_id(session, entry) for entry in manifest.papers]
    unresolved_entries = sum(paper_id is None for paper_id in resolved)
    collisions = len([paper_id for paper_id in resolved if paper_id is not None]) - len(
        {paper_id for paper_id in resolved if paper_id is not None}
    )
    error = None
    if unresolved or unresolved_entries or collisions:
        error = (
            f"unresolved_source_ids={unresolved}, unresolved_entries={unresolved_entries}, "
            f"canonical_collisions={collisions}"
        )
    status = _finish_run(session_factory, run_id, counts, error)
    typer.echo(f"run_id={run_id} {counts} entries={len(manifest.papers)} status={status}")
    if error:
        typer.echo(error, err=True)
        raise typer.Exit(1)


@app.command()
def run(
    profile: str = typer.Option(..., "--profile", help="Research profile slug"),
) -> None:
    """One-command radar run: upsert the profile, sync its optional reference
    manifest, discover since the last checkpoint, analyze only new or
    changed candidates, generate ideas only if new findings justify them,
    and write a dated delta report (BACKLOG.md P0)."""
    settings = _bootstrap()
    profiles_dir = PROFILES_DIR or _workspace().profiles_dir
    profile_path = profiles_dir / f"{profile}.yaml"
    if not profile_path.exists():
        raise typer.BadParameter(
            f"no profile file at {profile_path}; create it to add a new research line",
            param_hint="--profile",
        )
    session_factory = db.sessionmaker_for(db.get_engine())
    run_id = _start_run(session_factory, RunKind.DAILY.value, settings)

    adapters: AdapterRegistry = {}
    if settings.sources.openalex.enabled:
        adapters["openalex"] = OpenAlexAdapter(mailto=settings.sources.openalex.mailto or "")
    if settings.sources.arxiv.enabled:
        adapters["arxiv"] = ArxivAdapter()

    stats: dict[str, object] = {}
    error: str | None = None
    outcome = None

    async def _run() -> None:
        nonlocal outcome
        provider = _build_llm_provider(settings, session_factory)
        try:
            outcome = await run_profile(
                session_factory, provider, settings, adapters, profile_path, PROMPTS_DIR, run_id
            )
        finally:
            for adapter in adapters.values():
                await adapter.aclose()

    try:
        asyncio.run(_run())
    except BudgetExhausted as exc:
        error = f"BudgetExhausted: {exc}"
    except Exception as exc:  # noqa: BLE001 - a run must always be finalized
        error = f"{type(exc).__name__}: {exc}"

    if outcome is not None:
        stats = {
            "reference_papers": outcome.reference_papers,
            "reference_unresolved": outcome.reference_unresolved,
            "discovered_records": outcome.discovered_records,
            "newly_ingested_papers": outcome.newly_ingested_papers,
            "feedback_discovery_queries": outcome.feedback_discovery_queries,
            "candidates_analyzed": outcome.candidates_analyzed,
            "new_relevant_papers": outcome.new_relevant_papers,
            "ideas_generated": outcome.ideas_generated,
            "source_warnings": list(outcome.source_warnings),
            "report_path": outcome.report_path,
        }
    status = _finish_run(session_factory, run_id, stats, error)
    typer.echo(f"run_id={run_id} profile={profile} {stats} status={status}")
    if error:
        typer.echo(error, err=True)
        raise typer.Exit(1)


def _review_choice(prompt: str, allowed: set[str]) -> str:
    while True:
        choice = typer.prompt(prompt, default="", show_default=False).strip().lower()
        if choice in allowed:
            return choice
        typer.echo("Choose one of the displayed keys, Enter to skip, or q to quit.")


@app.command()
def review(
    profile: str = typer.Option(..., "--profile", help="Research profile slug"),
) -> None:
    """Review unresolved papers and ideas without making any model calls."""
    _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        bound_profile, profile_version = current_profile_version(session, profile)
        papers = pending_papers(session, bound_profile, profile_version)
        ideas = pending_ideas(session, bound_profile, profile_version)

        typer.echo(f"Pending: {len(papers)} papers, {len(ideas)} ideas")
        paper_changes = 0
        idea_changes = 0
        quit_requested = False

        paper_statuses = {
            "s": PaperFeedbackStatus.SEEN,
            "r": PaperFeedbackStatus.WORTH_READING,
            "u": PaperFeedbackStatus.USEFUL,
            "i": PaperFeedbackStatus.IRRELEVANT,
        }
        for index, item in enumerate(papers, start=1):
            authors = ", ".join(item.authors[:5]) or "Authors unavailable"
            if len(item.authors) > 5:
                authors += " et al."
            typer.echo("")
            typer.echo(f"Paper {index}/{len(papers)}: {item.paper.title}")
            typer.echo(f"Authors: {authors}")
            typer.echo(
                f"Radar: {item.assessment.relevance} / {item.assessment.recommended_action}"
            )
            choice = _review_choice(
                "[u] useful  [r] worth reading  [s] seen  [i] irrelevant  [Enter] skip  [q] quit",
                {*paper_statuses, "", "q"},
            )
            if choice == "q":
                quit_requested = True
                break
            if choice:
                set_paper_feedback(
                    session, bound_profile.id, item.paper.id, paper_statuses[choice]
                )
                session.commit()
                paper_changes += 1

        if not quit_requested:
            idea_statuses = {
                "p": IdeaFeedbackStatus.PURSUED,
                "k": IdeaFeedbackStatus.PARKED,
                "d": IdeaFeedbackStatus.DISMISSED,
            }
            for index, idea in enumerate(ideas, start=1):
                typer.echo("")
                typer.echo(f"Idea {index}/{len(ideas)}: {idea.title}")
                typer.echo(f"Question: {idea.research_question}")
                typer.echo(f"First test: {idea.first_test}")
                choice = _review_choice(
                    "[p] pursue  [k] park  [d] dismiss  [Enter] skip  [q] quit",
                    {*idea_statuses, "", "q"},
                )
                if choice == "q":
                    break
                if choice:
                    set_idea_feedback(session, bound_profile, idea.id, idea_statuses[choice])
                    session.commit()
                    idea_changes += 1

    typer.echo(f"Saved: {paper_changes} paper decisions, {idea_changes} idea decisions")


@app.command()
def radar(
    profile: str = typer.Option(..., "--profile", help="Research profile slug"),
    since: str | None = typer.Option(None, "--since", help="Publication date floor, YYYY-MM-DD"),
    manifest_path: str | None = typer.Option(None, "--manifest", help="Analyze only manifest papers"),
    limit: int | None = typer.Option(None, min=1, help="Maximum papers"),
) -> None:
    """Digest papers and assess their impact for one research profile."""
    since_date = _parse_date(since, "--since")
    settings = _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        current_profile_version(session, profile)
        if manifest_path:
            paper_ids = sorted(resolve_manifest_paper_ids(session, load_manifest(manifest_path)))
        else:
            statement = select(Paper.id).where(
                Paper.ingestion_status == IngestionStatus.NORMALIZED.value,
                Paper.is_duplicate_of.is_(None),
            )
            if since_date:
                statement = statement.where(Paper.publication_date >= since_date)
            statement = statement.order_by(Paper.publication_date.desc().nullslast(), Paper.id.desc())
            paper_ids = list(session.execute(statement).scalars())
        paper_ids = paper_ids[: limit or settings.radar.default_max_papers]

    run_id = _start_run(session_factory, RunKind.RADAR.value, settings)
    counts: dict[str, object] = {
        "papers": len(paper_ids),
        "digests_created": 0,
        "assessments_created": 0,
        "insufficient_input": 0,
        "failed": 0,
        "relevance": {},
    }
    paper_errors: list[str] = []
    error: str | None = None

    async def _run() -> None:
        provider = _build_llm_provider(settings, session_factory)
        relevance_counts: dict[str, int] = {}
        try:
            for paper_id in paper_ids:
                try:
                    with session_factory() as session:
                        bound_profile, version = current_profile_version(session, profile)
                        paper = session.get(Paper, paper_id)
                        assert paper is not None
                        outcome = await run_radar_for_paper(
                            session,
                            provider,
                            settings.models.cheap.model,
                            paper,
                            bound_profile,
                            version,
                            run_id,
                            PROMPTS_DIR,
                            settings.radar,
                        )
                        session.commit()
                except BudgetExhausted:
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate failures to one paper
                    message = f"paper_id={paper_id} {type(exc).__name__}: {exc}"
                    paper_errors.append(message)
                    counts["failed"] = cast(int, counts["failed"]) + 1
                    logger.bind(run_id=run_id, paper_id=paper_id, stage="radar").error(
                        "radar.paper.failed", error=f"{type(exc).__name__}: {exc}"
                    )
                    continue
                counts["digests_created"] = cast(int, counts["digests_created"]) + int(
                    outcome.digest_created
                )
                counts["assessments_created"] = cast(int, counts["assessments_created"]) + int(
                    outcome.assessment_created
                )
                if outcome.digest_status == "insufficient_input":
                    counts["insufficient_input"] = cast(int, counts["insufficient_input"]) + 1
                if outcome.relevance:
                    relevance_counts[outcome.relevance] = (
                        relevance_counts.get(outcome.relevance, 0) + 1
                    )
        finally:
            counts["relevance"] = relevance_counts

    try:
        asyncio.run(_run())
    except BudgetExhausted as exc:
        error = f"BudgetExhausted: {exc}"
    except Exception as exc:  # noqa: BLE001 - a run must always be finalized
        error = f"{type(exc).__name__}: {exc}"
    if error is None and paper_errors:
        details = "; ".join(paper_errors[:5])
        error = f"{len(paper_errors)} paper(s) failed: {details}"
    status = _finish_run(session_factory, run_id, counts, error)
    typer.echo(f"run_id={run_id} {counts} status={status}")
    if error:
        typer.echo(error, err=True)
        raise typer.Exit(1)


@app.command()
def ideas(
    profile: str = typer.Option(..., "--profile", help="Research profile slug"),
    since: str | None = typer.Option(None, "--since", help="Publication date floor, YYYY-MM-DD"),
    max_papers: int | None = typer.Option(None, "--max-papers", min=2),
) -> None:
    """Combine relevant findings into zero to three sourced idea seeds."""
    since_date = _parse_date(since, "--since")
    settings = _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    run_id = _start_run(session_factory, RunKind.IDEAS.value, settings)
    stats: dict[str, object] = {}
    error: str | None = None

    async def _run() -> None:
        provider = _build_llm_provider(settings, session_factory)
        with session_factory() as session:
            bound_profile, version = current_profile_version(session, profile)
            outcome = await generate_ideas(
                session,
                provider,
                settings.models.strong.model,
                bound_profile,
                version,
                run_id,
                PROMPTS_DIR,
                settings.radar,
                since=since_date,
                max_papers=max_papers,
            )
            session.commit()
        stats.update(
            status=outcome.status,
            idea_ids=outcome.idea_ids,
            source_papers=outcome.source_papers,
            source_findings=outcome.source_findings,
        )

    try:
        asyncio.run(_run())
    except BudgetExhausted as exc:
        error = f"BudgetExhausted: {exc}"
    except Exception as exc:  # noqa: BLE001 - a run must always be finalized
        error = f"{type(exc).__name__}: {exc}"
    status = _finish_run(session_factory, run_id, stats, error)
    typer.echo(f"run_id={run_id} {stats} status={status}")
    if error:
        typer.echo(error, err=True)
        raise typer.Exit(1)


@app.command()
def brief(
    profile: str = typer.Option(..., "--profile", help="Research profile slug"),
    since: str | None = typer.Option(None, "--since", help="Publication date floor, YYYY-MM-DD"),
    output: str | None = typer.Option(None, "--output", help="Markdown output path"),
) -> None:
    """Export the current radar state without another LLM call."""
    since_date = _parse_date(since, "--since")
    settings = _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        bound_profile, version = current_profile_version(session, profile)
        markdown = render_brief(session, bound_profile, version, since=since_date)
    path = (
        _workspace().require_contained(output)
        if output
        else Path(settings.output.base_dir) / "radar" / f"{profile}.md"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    typer.echo(str(path.resolve()))


@app.command(name="fetch-fulltext")
def fetch_fulltext(
    manifest_path: str = typer.Option(..., "--manifest", help="Manifest YAML"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    refresh: bool = typer.Option(False, "--refresh"),
) -> None:
    """Optionally acquire and extract PDFs for user-selected papers."""
    manifest = load_manifest(manifest_path)
    settings = _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        paper_ids = sorted(resolve_manifest_paper_ids(session, manifest))
    if dry_run:
        with session_factory() as session:
            for paper_id in paper_ids:
                paper = session.get(Paper, paper_id)
                assert paper is not None
                typer.echo(f"paper_id={paper.id} title={paper.title!r}")
                for candidate in discover_candidates(session, paper.id):
                    typer.echo(f"  {candidate.source_kind} {sanitize_url(candidate.url)}")
        return

    run_id = _start_run(session_factory, RunKind.INGEST.value, settings)
    counts = {"ready": 0, "reused": 0, "unavailable": 0, "failed": 0}
    error: str | None = None

    async def _run() -> None:
        async with httpx.AsyncClient(headers={"User-Agent": settings.full_text.user_agent}) as client:
            for paper_id in paper_ids:
                with session_factory() as session:
                    paper = session.get(Paper, paper_id)
                    assert paper is not None
                    if not refresh and select_preferred_document(session, paper_id, settings.full_text):
                        paper.full_text_available = True
                        session.commit()
                        counts["reused"] += 1
                        counts["ready"] += 1
                        continue
                    attempts = await fetch_fulltext_for_paper(
                        session, client, paper, settings.full_text, run_id
                    )
                    last = attempts[-1] if attempts else None
                    if last is None or last.paper_document_id is None:
                        counts["unavailable"] += 1
                        session.commit()
                        continue
                    document = session.get(PaperDocument, last.paper_document_id)
                    assert document is not None
                    if document.extraction_status == TextExtractionStatus.PENDING.value:
                        run_extraction(session, document, settings.full_text)
                    if (
                        document.identity_status == DocumentIdentityStatus.VERIFIED.value
                        and document.extraction_status == TextExtractionStatus.EXTRACTED.value
                    ):
                        paper.full_text_available = True
                        counts["ready"] += 1
                    else:
                        counts["failed"] += 1
                    session.commit()

    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    status = _finish_run(session_factory, run_id, counts, error)
    typer.echo(f"run_id={run_id} {counts} status={status}")
    if error:
        typer.echo(error, err=True)
        raise typer.Exit(1)


@app.command(name="import-fulltext")
def import_fulltext(
    paper_id: int = typer.Argument(...),
    path: str = typer.Argument(...),
    version_kind: str = typer.Option(DocumentVersionKind.UNKNOWN.value, "--version-kind"),
) -> None:
    """Attach a manually downloaded PDF to a canonical paper."""
    valid = {item.value for item in DocumentVersionKind}
    if version_kind not in valid:
        raise typer.BadParameter(f"expected one of {sorted(valid)}", param_hint="--version-kind")
    settings = _bootstrap()
    session_factory = db.sessionmaker_for(db.get_engine())
    with session_factory() as session:
        paper = session.get(Paper, paper_id)
        if paper is None:
            raise typer.BadParameter(f"unknown paper_id={paper_id}")
        document = import_manual_document(
            session, paper, path, version_kind=version_kind, config=settings.full_text
        )
        run_extraction(session, document, settings.full_text)
        if (
            document.identity_status == DocumentIdentityStatus.VERIFIED.value
            and document.extraction_status == TextExtractionStatus.EXTRACTED.value
        ):
            paper.full_text_available = True
        session.commit()
        typer.echo(
            f"paper_document_id={document.id} identity={document.identity_status} "
            f"extraction={document.extraction_status}"
        )


@app.command(name="init-db")
def init_db() -> None:
    """Apply Alembic migrations."""
    from importlib.resources import files

    from alembic import command
    from alembic.config import Config

    workspace = _workspace()
    load_dotenv(workspace.env_file, override=False)
    configured = os.environ.get("SCHOLADAR_CONFIG") or os.environ.get("RESEARCH_INTEL_CONFIG")
    config_path = workspace.resolve_user_path(configured) if configured else workspace.config_file
    settings = resolve_workspace_paths(load_settings(config_path), workspace.root)
    os.environ[settings.database.url_env] = settings.database.resolve_url()
    migration_root = files("research_intel").joinpath("migrations")
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(migration_root))
    command.upgrade(alembic_config, "head")
    typer.echo("Database is at the latest migration.")


@app.command()
def serve(
    port: int = typer.Option(8765, "--port", min=1024, max=65535),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser automatically"),
    demo: bool = typer.Option(False, "--demo", help="Read-only sample; no database, network, or API key"),
) -> None:
    """Open the local single-user research radar interface."""
    import threading
    import webbrowser

    import uvicorn

    from research_intel.web.app import create_app
    from research_intel.web.readiness import inspect_readiness
    from research_intel.web.setup_service import scaffold_workspace

    workspace = _workspace()
    if not demo:
        workspace = scaffold_workspace(workspace)
    base_url = f"http://127.0.0.1:{port}"
    url = (
        f"{base_url}/onboarding"
        if not demo and not inspect_readiness(workspace).ready
        else base_url
    )
    if not no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    typer.echo(f"Scholadar is running at {url}")
    typer.echo("Keep this window open. Press Ctrl+C to stop.")
    uvicorn.run(create_app(workspace, demo=demo), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    app()
