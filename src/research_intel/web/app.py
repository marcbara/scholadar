from __future__ import annotations

import asyncio
import threading
from importlib.resources import files
from typing import Any

import yaml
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
from research_intel.workspace import WorkspacePaths, update_env_file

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


def _split_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


def _form_text(form: Any, key: str) -> str:
    value = form.get(key)
    if not isinstance(value, str):
        raise ValueError(f"missing text field: {key}")
    return value


def _runtime_error(request: Request, workspace: WorkspacePaths, error: Exception) -> HTMLResponse:
    return _templates.TemplateResponse(
        request,
        "error.html",
        {"workspace": workspace, "title": "Setup required", "error": str(error)},
        status_code=503,
    )


def create_app(workspace: WorkspacePaths, *, demo: bool = False) -> FastAPI:
    app = FastAPI(title="Scholadar", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=str(_resources.joinpath("static"))), name="static")

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        if demo:
            return _templates.TemplateResponse(
                request,
                "demo.html",
                {"title": "Research radar", "demo": True, "workspace": workspace},
            )
        definitions = _profile_files(workspace)
        try:
            context = load_runtime(workspace)
            with context.session_factory() as session:
                runs = list(session.execute(select(Run).order_by(Run.id.desc()).limit(12)).scalars())
        except Exception as exc:  # noqa: BLE001
            return _runtime_error(request, workspace, exc)
        return _templates.TemplateResponse(
            request,
            "dashboard.html",
            {
                "title": "Research radar",
                "workspace": workspace,
                "profiles": definitions,
                "runs": runs,
                "active_profiles": _active_profiles.copy(),
            },
        )

    @app.get("/setup", response_class=HTMLResponse)
    def setup(request: Request, saved: bool = False) -> HTMLResponse:
        raw: dict[str, Any] = {}
        error = None
        if workspace.config_file.is_file():
            try:
                raw = yaml.safe_load(workspace.config_file.read_text(encoding="utf-8")) or {}
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
        return _templates.TemplateResponse(
            request,
            "setup.html",
            {"title": "Setup", "workspace": workspace, "config": raw, "error": error, "saved": saved},
        )

    @app.post("/setup")
    async def save_setup(request: Request) -> Response:
        form = await request.form()
        raw: dict[str, Any] = {}
        try:
            cheap_model = _form_text(form, "cheap_model").strip()
            strong_model = _form_text(form, "strong_model").strip()
            raw = yaml.safe_load(workspace.config_file.read_text(encoding="utf-8")) or {}
            raw.setdefault("system", {})["timezone"] = _form_text(form, "timezone").strip()
            raw.setdefault("sources", {}).setdefault("openalex", {}).update(
                {
                    "enabled": form.get("openalex_enabled") == "on",
                    "mailto": _form_text(form, "mailto").strip(),
                }
            )
            raw["sources"].setdefault("arxiv", {})["enabled"] = form.get("arxiv_enabled") == "on"
            raw.setdefault("models", {})["cheap"] = {
                "provider": "anthropic",
                "model": cheap_model,
                "kind": "paid",
            }
            raw["models"]["strong"] = {
                "provider": "anthropic",
                "model": strong_model,
                "kind": "paid",
            }
            raw.setdefault("pricing", {})["anthropic"] = {
                cheap_model: {
                    "input": float(_form_text(form, "cheap_input_price")),
                    "output": float(_form_text(form, "cheap_output_price")),
                },
                strong_model: {
                    "input": float(_form_text(form, "strong_input_price")),
                    "output": float(_form_text(form, "strong_output_price")),
                },
            }
            raw.setdefault("limits", {}).update(
                {
                    "max_daily_llm_cost_eur": float(_form_text(form, "daily_budget")),
                    "max_monthly_llm_cost_eur": float(_form_text(form, "monthly_budget")),
                    "max_frontier_calls_per_day": int(_form_text(form, "frontier_calls")),
                }
            )
            from research_intel.config import Settings

            Settings.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            return _templates.TemplateResponse(
                request,
                "setup.html",
                {"title": "Setup", "workspace": workspace, "config": raw, "error": str(exc), "saved": False},
                status_code=422,
            )
        temp = workspace.config_file.with_suffix(".yaml.tmp")
        temp.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        temp.replace(workspace.config_file)
        secret_updates = {
            key: value
            for key, value in {
                "DATABASE_URL": str(form.get("database_url", "")).strip(),
                "ANTHROPIC_API_KEY": str(form.get("anthropic_api_key", "")).strip(),
            }.items()
            if value
        }
        if secret_updates:
            update_env_file(workspace.env_file, secret_updates)
        return RedirectResponse("/setup?saved=true", status_code=303)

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
        return _templates.TemplateResponse(
            request,
            "profile.html",
            {
                "title": profile.name,
                "workspace": workspace,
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
        )

    @app.post("/profiles/{slug}/run")
    def launch_run(slug: str) -> RedirectResponse:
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
    def new_profile(request: Request) -> HTMLResponse:
        return _templates.TemplateResponse(
            request,
            "profile_form.html",
            {"title": "New research line", "workspace": workspace, "definition": None, "error": None},
        )

    @app.get("/profiles/{slug}/edit", response_class=HTMLResponse)
    def edit_profile(request: Request, slug: str) -> HTMLResponse:
        path = workspace.profile_path(slug)
        if not path.is_file():
            raise HTTPException(404, "profile file not found")
        return _templates.TemplateResponse(
            request,
            "profile_form.html",
            {
                "title": "Edit research line",
                "workspace": workspace,
                "definition": load_profile(path),
                "error": None,
            },
        )

    @app.post("/profile/save", response_class=HTMLResponse)
    async def save_profile(request: Request) -> Response:
        form = await request.form()
        slug = str(form.get("slug", "")).strip()
        existing_path = workspace.profile_path(slug)
        existing: dict[str, Any] = {}
        if existing_path.is_file():
            existing = load_profile(existing_path).model_dump(mode="json")
        list_fields = (
            "research_questions",
            "problem_classes",
            "methods",
            "domains",
            "adjacent_domains",
            "current_hypotheses",
            "desired_capabilities",
            "keywords",
            "exclusions",
            "practical_constraints",
        )
        payload = {
            **existing,
            "slug": slug,
            "name": str(form.get("name", "")),
            "description": str(form.get("description", "")),
            "reference_manifest": str(form.get("reference_manifest", "")).strip() or None,
            "anchors": existing.get("anchors", []),
        }
        payload.update({field: _split_lines(str(form.get(field, ""))) for field in list_fields})
        try:
            definition = ResearchProfileDefinition.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            return _templates.TemplateResponse(
                request,
                "profile_form.html",
                {"title": "Research line", "workspace": workspace, "definition": payload, "error": str(exc)},
                status_code=422,
            )
        output = workspace.profile_path(definition.slug)
        temp = output.with_suffix(".yaml.tmp")
        temp.write_text(
            yaml.safe_dump(definition.model_dump(mode="json", exclude_none=True), sort_keys=False),
            encoding="utf-8",
        )
        temp.replace(output)
        return RedirectResponse(f"/profiles/{definition.slug}", status_code=303)

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request) -> HTMLResponse:
        try:
            context = load_runtime(workspace)
            with context.session_factory() as session:
                runs = list(session.execute(select(Run).order_by(Run.id.desc()).limit(100)).scalars())
        except Exception as exc:  # noqa: BLE001
            return _runtime_error(request, workspace, exc)
        return _templates.TemplateResponse(
            request, "history.html", {"title": "Run history", "workspace": workspace, "runs": runs}
        )

    @app.get("/about", response_class=HTMLResponse)
    def about(request: Request) -> HTMLResponse:
        return _templates.TemplateResponse(
            request, "about.html", {"title": "About and license", "workspace": workspace}
        )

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
        return _templates.TemplateResponse(
            request,
            "report.html",
            {
                "title": f"Run {run_id} report",
                "workspace": workspace,
                "report_html": _markdown.render(report_path.read_text(encoding="utf-8")),
            },
        )

    return app
