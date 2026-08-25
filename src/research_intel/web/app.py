from __future__ import annotations

import asyncio
import threading
from importlib.resources import files
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from sqlalchemy import select

from research_intel.models.enums import IdeaFeedbackStatus, PaperFeedbackStatus
from research_intel.models.run import Run
from research_intel.radar.feedback import (
    pending_ideas,
    pending_papers,
    set_idea_feedback,
    set_paper_feedback,
)
from research_intel.radar.profiles import ResearchProfileDefinition, current_profile_version, load_profile
from research_intel.runtime import execute_profile_run, finish_run, load_runtime, start_run
from research_intel.web.profile_wizard import form_payload, reference_text, save_profile
from research_intel.web.readiness import Readiness, inspect_readiness
from research_intel.web.setup_service import (
    SetupInput,
    apply_setup,
    read_public_config,
    secret_presence,
)
from research_intel.workspace import WorkspacePaths

_resources = files("research_intel.resources").joinpath("web")
_templates = Jinja2Templates(directory=str(_resources.joinpath("templates")))
_markdown = MarkdownIt("commonmark", {"html": False, "linkify": False})
_active_profiles: set[str] = set()
_active_lock = threading.Lock()


def _profile_files(workspace: WorkspacePaths) -> list[ResearchProfileDefinition]:
    definitions: list[ResearchProfileDefinition] = []
    if not workspace.profiles_dir.is_dir():
        return definitions
    for path in sorted(workspace.profiles_dir.glob("*.yaml")):
        try:
            definitions.append(load_profile(path))
        except Exception:
            continue
    return definitions


def _form_text(form: Any, key: str, default: str = "") -> str:
    value = form.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"missing text field: {key}")
    return value


def _optional_float(form: Any, key: str) -> float | None:
    value = _form_text(form, key).strip()
    return float(value) if value else None


def _setup_input(form: Any, *, settings: bool = False) -> SetupInput:
    return SetupInput(
        database_mode="existing" if settings else _form_text(form, "database_mode", "local"),
        database_url=_form_text(form, "database_url"),
        anthropic_api_key=_form_text(form, "anthropic_api_key"),
        mailto=_form_text(form, "mailto"),
        timezone=_form_text(form, "timezone", "Europe/Madrid"),
        daily_budget=float(_form_text(form, "daily_budget", "5")),
        monthly_budget=float(_form_text(form, "monthly_budget", "100")),
        frontier_calls=int(_form_text(form, "frontier_calls", "10")),
        openalex_enabled=form.get("openalex_enabled") == "on",
        arxiv_enabled=form.get("arxiv_enabled") == "on",
        cheap_model=_form_text(form, "cheap_model").strip() or None,
        strong_model=_form_text(form, "strong_model").strip() or None,
        cheap_input_price=_optional_float(form, "cheap_input_price"),
        cheap_output_price=_optional_float(form, "cheap_output_price"),
        strong_input_price=_optional_float(form, "strong_input_price"),
        strong_output_price=_optional_float(form, "strong_output_price"),
    )


def _runtime_error(
    request: Request, workspace: WorkspacePaths, error: Exception, readiness: Readiness | None = None
) -> HTMLResponse:
    return _templates.TemplateResponse(
        request,
        "error.html",
        {
            "workspace": workspace,
            "title": "Scholadar needs attention",
            "error": str(error),
            "configured": bool(readiness and readiness.ready),
        },
        status_code=503,
    )


def create_app(workspace: WorkspacePaths, *, demo: bool = False) -> FastAPI:
    app = FastAPI(title="Scholadar", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=str(_resources.joinpath("static"))), name="static")

    def render(
        request: Request,
        template: str,
        values: dict[str, Any],
        *,
        status_code: int = 200,
        configured: bool | None = None,
    ) -> HTMLResponse:
        if configured is None:
            configured = inspect_readiness(workspace, check_database=False).ready
        return _templates.TemplateResponse(
            request,
            template,
            {"workspace": workspace, "configured": configured, "demo": demo, **values},
            status_code=status_code,
        )

    def launch_background_run(slug: str) -> int:
        profile_path = workspace.profile_path(slug)
        if not profile_path.is_file():
            raise HTTPException(404, "profile file not found")
        with _active_lock:
            if slug in _active_profiles:
                raise HTTPException(409, "this profile is already running")
            _active_profiles.add(slug)
        try:
            context = load_runtime(workspace)
            run_id = start_run(context, slug)
        except Exception:
            with _active_lock:
                _active_profiles.discard(slug)
            raise

        def worker() -> None:
            outcome = None
            error = None
            try:
                outcome = asyncio.run(execute_profile_run(context, slug, run_id))
            except Exception as exc:  # noqa: BLE001 - background runs must always finalize
                error = f"{type(exc).__name__}: {exc}"
            finally:
                finish_run(context.session_factory, run_id, outcome, error)
                with _active_lock:
                    _active_profiles.discard(slug)

        threading.Thread(target=worker, name=f"radar-{slug}-{run_id}", daemon=True).start()
        return run_id

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> Response:
        if demo:
            return render(request, "demo.html", {"title": "Research radar"}, configured=False)
        readiness = inspect_readiness(workspace)
        if not readiness.ready:
            return RedirectResponse("/onboarding", status_code=307)
        definitions = _profile_files(workspace)
        try:
            context = load_runtime(workspace)
            with context.session_factory() as session:
                runs = list(session.execute(select(Run).order_by(Run.id.desc()).limit(12)).scalars())
        except Exception as exc:  # noqa: BLE001
            return _runtime_error(request, workspace, exc, readiness)
        return render(
            request,
            "dashboard.html",
            {
                "title": "Research radar",
                "profiles": definitions,
                "runs": runs,
                "active_profiles": _active_profiles.copy(),
            },
            configured=True,
        )

    @app.get("/onboarding", response_class=HTMLResponse)
    def onboarding(request: Request) -> Response:
        readiness = inspect_readiness(workspace)
        if readiness.ready:
            return RedirectResponse("/", status_code=307)
        return render(
            request,
            "onboarding.html",
            {
                "title": "Welcome",
                "config": read_public_config(workspace),
                "readiness": readiness,
                "error": None,
            },
            configured=False,
        )

    @app.post("/onboarding", response_class=HTMLResponse)
    async def save_onboarding(request: Request) -> Response:
        form = await request.form()
        try:
            apply_setup(workspace, _setup_input(form))
        except Exception as exc:  # noqa: BLE001 - rendered without submitted secrets
            return render(
                request,
                "onboarding.html",
                {
                    "title": "Welcome",
                    "config": read_public_config(workspace),
                    "readiness": inspect_readiness(workspace),
                    "error": str(exc),
                },
                status_code=422,
                configured=False,
            )
        return RedirectResponse("/profile/new?welcome=true", status_code=303)

    @app.get("/setup")
    def legacy_setup() -> RedirectResponse:
        target = "/settings" if inspect_readiness(workspace).ready else "/onboarding"
        return RedirectResponse(target, status_code=307)

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, saved: bool = False) -> HTMLResponse:
        readiness = inspect_readiness(workspace)
        return render(
            request,
            "settings.html",
            {
                "title": "Settings",
                "config": read_public_config(workspace),
                "secrets": secret_presence(workspace),
                "readiness": readiness,
                "error": None,
                "saved": saved,
            },
            configured=readiness.ready,
        )

    @app.post("/setup")
    @app.post("/settings")
    async def save_settings(request: Request) -> Response:
        form = await request.form()
        try:
            apply_setup(workspace, _setup_input(form, settings=True))
        except Exception as exc:  # noqa: BLE001 - rendered without submitted secrets
            readiness = inspect_readiness(workspace)
            return render(
                request,
                "settings.html",
                {
                    "title": "Settings",
                    "config": read_public_config(workspace),
                    "secrets": secret_presence(workspace),
                    "readiness": readiness,
                    "error": str(exc),
                    "saved": False,
                },
                status_code=422,
                configured=readiness.ready,
            )
        return RedirectResponse("/settings?saved=true", status_code=303)

    @app.get("/profiles/{slug}", response_class=HTMLResponse)
    def profile_detail(request: Request, slug: str, run_id: int | None = None) -> HTMLResponse:
        try:
            context = load_runtime(workspace)
            with context.session_factory() as session:
                profile, version = current_profile_version(session, slug)
                papers = pending_papers(session, profile, version)
                ideas = pending_ideas(session, profile, version)
                runs = [
                    row
                    for row in session.execute(select(Run).order_by(Run.id.desc()).limit(100)).scalars()
                    if (row.stats or {}).get("profile_slug") == slug
                ][:10]
        except Exception as exc:  # noqa: BLE001
            return _runtime_error(request, workspace, exc)
        return render(
            request,
            "profile.html",
            {
                "title": profile.name,
                "profile": profile,
                "version": version,
                "papers": papers,
                "ideas": ideas,
                "runs": runs,
                "run_id": run_id,
                "is_running": slug in _active_profiles,
                "paper_statuses": [item.value for item in PaperFeedbackStatus],
                "idea_statuses": [item.value for item in IdeaFeedbackStatus],
            },
            configured=True,
        )

    @app.post("/profiles/{slug}/run")
    def launch_run(slug: str) -> RedirectResponse:
        run_id = launch_background_run(slug)
        return RedirectResponse(f"/profiles/{slug}?run_id={run_id}", status_code=303)

    @app.get("/api/runs/{run_id}")
    def run_status(run_id: int) -> JSONResponse:
        context = load_runtime(workspace)
        with context.session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "run not found")
            return JSONResponse(
                {
                    "id": run.id,
                    "status": run.status,
                    "stats": run.stats or {},
                    "error": run.error,
                    "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                }
            )

    @app.post("/profiles/{slug}/papers/{paper_id}/feedback")
    async def paper_feedback(request: Request, slug: str, paper_id: int) -> RedirectResponse:
        form = await request.form()
        try:
            status = PaperFeedbackStatus(str(form.get("status", "")))
        except ValueError as exc:
            raise HTTPException(400, "invalid paper feedback") from exc
        context = load_runtime(workspace)
        with context.session_factory() as session:
            profile, _ = current_profile_version(session, slug)
            set_paper_feedback(session, profile.id, paper_id, status)
            session.commit()
        return RedirectResponse(f"/profiles/{slug}", status_code=303)

    @app.post("/profiles/{slug}/ideas/{idea_id}/feedback")
    async def idea_feedback(request: Request, slug: str, idea_id: int) -> RedirectResponse:
        form = await request.form()
        try:
            status = IdeaFeedbackStatus(str(form.get("status", "")))
        except ValueError as exc:
            raise HTTPException(400, "invalid idea feedback") from exc
        context = load_runtime(workspace)
        with context.session_factory() as session:
            profile, _ = current_profile_version(session, slug)
            set_idea_feedback(session, profile, idea_id, status)
            session.commit()
        return RedirectResponse(f"/profiles/{slug}", status_code=303)

    @app.get("/profile/new", response_class=HTMLResponse)
    def new_profile(request: Request, welcome: bool = False) -> Response:
        if not demo and not inspect_readiness(workspace).ready:
            return RedirectResponse("/onboarding", status_code=307)
        return render(
            request,
            "profile_form.html",
            {
                "title": "Create your research line",
                "definition": None,
                "reference_papers": "",
                "existing_slug": None,
                "error": None,
                "welcome": welcome,
            },
            configured=not demo,
        )

    @app.get("/profiles/{slug}/edit", response_class=HTMLResponse)
    def edit_profile(request: Request, slug: str) -> HTMLResponse:
        path = workspace.profile_path(slug)
        if not path.is_file():
            raise HTTPException(404, "profile file not found")
        definition = load_profile(path)
        return render(
            request,
            "profile_form.html",
            {
                "title": "Edit research line",
                "definition": definition,
                "reference_papers": reference_text(workspace, definition),
                "existing_slug": slug,
                "error": None,
                "welcome": False,
            },
            configured=True,
        )

    @app.post("/profile/save", response_class=HTMLResponse)
    async def save_profile_route(request: Request) -> Response:
        form = await request.form()
        existing_slug = _form_text(form, "existing_slug").strip() or None
        try:
            definition, references = form_payload(
                form, workspace=workspace, existing_slug=existing_slug
            )
            save_profile(workspace, definition, references)
        except Exception as exc:  # noqa: BLE001 - validation is returned in context
            payload = {key: str(value) for key, value in form.items() if isinstance(value, str)}
            return render(
                request,
                "profile_form.html",
                {
                    "title": "Research line",
                    "definition": payload,
                    "reference_papers": _form_text(form, "reference_papers"),
                    "existing_slug": existing_slug,
                    "error": str(exc),
                    "welcome": False,
                },
                status_code=422,
                configured=True,
            )
        if form.get("action") == "run":
            run_id = launch_background_run(definition.slug)
            return RedirectResponse(f"/profiles/{definition.slug}?run_id={run_id}", status_code=303)
        return RedirectResponse(f"/profiles/{definition.slug}", status_code=303)

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request) -> Response:
        if not demo and not inspect_readiness(workspace).ready:
            return RedirectResponse("/onboarding", status_code=307)
        try:
            context = load_runtime(workspace)
            with context.session_factory() as session:
                runs = list(session.execute(select(Run).order_by(Run.id.desc()).limit(100)).scalars())
        except Exception as exc:  # noqa: BLE001
            return _runtime_error(request, workspace, exc)
        return render(request, "history.html", {"title": "Run history", "runs": runs}, configured=True)

    @app.get("/about", response_class=HTMLResponse)
    def about(request: Request) -> HTMLResponse:
        return render(request, "about.html", {"title": "About and license"})

    @app.get("/reports/{run_id}", response_class=HTMLResponse)
    def report(request: Request, run_id: int) -> HTMLResponse:
        context = load_runtime(workspace)
        with context.session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "run not found")
            report_value = (run.stats or {}).get("report_path")
        if not report_value:
            raise HTTPException(404, "this run has no report")
        try:
            report_path = workspace.require_contained(str(report_value))
        except ValueError as exc:
            raise HTTPException(400, "unsafe report path") from exc
        if not report_path.is_file():
            raise HTTPException(404, "report file not found")
        return render(
            request,
            "report.html",
            {
                "title": f"Run {run_id} report",
                "report_html": _markdown.render(report_path.read_text(encoding="utf-8")),
            },
            configured=True,
        )

    return app
