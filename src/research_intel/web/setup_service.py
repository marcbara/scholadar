"""Safe setup operations shared by onboarding and Settings."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

import yaml
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import create_engine, text

from research_intel.config import Settings
from research_intel.resources import resource_text
from research_intel.workspace import WorkspacePaths, initialize_workspace, update_env_file

LOCAL_DATABASE_URL = "postgresql+psycopg://research_intel:research_intel@localhost:5433/research_intel"


@dataclass(frozen=True)
class SetupInput:
    database_mode: str
    database_url: str
    anthropic_api_key: str
    mailto: str
    timezone: str
    daily_budget: float
    monthly_budget: float
    frontier_calls: int
    openalex_enabled: bool = True
    arxiv_enabled: bool = True
    cheap_model: str | None = None
    strong_model: str | None = None
    cheap_input_price: float | None = None
    cheap_output_price: float | None = None
    strong_input_price: float | None = None
    strong_output_price: float | None = None


def scaffold_workspace(workspace: WorkspacePaths) -> WorkspacePaths:
    """Create only operational files; first-run users create profiles in the UI."""
    workspace = initialize_workspace(workspace.root)
    if not workspace.env_file.exists():
        workspace.env_file.write_text(
            "# Local secrets. Never commit this file.\nDATABASE_URL=\nANTHROPIC_API_KEY=\n",
            encoding="utf-8",
        )
    if not workspace.config_file.exists():
        workspace.config_file.write_text(
            resource_text("templates", "config.example.yaml"), encoding="utf-8"
        )
    compose_path = workspace.root / "compose.yaml"
    if not compose_path.exists():
        compose_path.write_text(resource_text("templates", "compose.yaml"), encoding="utf-8")
    launcher_path = workspace.root / "start-scholadar.cmd"
    if not launcher_path.exists():
        launcher_path.write_text(
            resource_text("templates", "start-scholadar.cmd").replace(
                "__PYTHON_EXECUTABLE__", sys.executable
            ),
            encoding="utf-8",
        )
    return workspace


def read_public_config(workspace: WorkspacePaths) -> dict[str, Any]:
    if not workspace.config_file.is_file():
        return {}
    return yaml.safe_load(workspace.config_file.read_text(encoding="utf-8")) or {}


def secret_presence(workspace: WorkspacePaths) -> dict[str, bool]:
    values = dotenv_values(workspace.env_file) if workspace.env_file.is_file() else {}
    return {
        "database_url": bool(str(values.get("DATABASE_URL") or "").strip()),
        "anthropic_api_key": bool(str(values.get("ANTHROPIC_API_KEY") or "").strip()),
    }


def _existing_secret(workspace: WorkspacePaths, key: str) -> str:
    values = dotenv_values(workspace.env_file) if workspace.env_file.is_file() else {}
    return str(values.get(key) or "").strip()


def build_candidate_config(workspace: WorkspacePaths, setup: SetupInput) -> dict[str, Any]:
    raw = read_public_config(workspace)
    if not raw:
        raw = yaml.safe_load(resource_text("templates", "config.example.yaml")) or {}
    raw.setdefault("system", {})["timezone"] = setup.timezone.strip()
    sources = raw.setdefault("sources", {})
    sources.setdefault("openalex", {}).update(
        {"enabled": setup.openalex_enabled, "mailto": setup.mailto.strip()}
    )
    sources.setdefault("arxiv", {})["enabled"] = setup.arxiv_enabled
    limits = raw.setdefault("limits", {})
    limits.update(
        {
            "max_daily_llm_cost_eur": setup.daily_budget,
            "max_monthly_llm_cost_eur": setup.monthly_budget,
            "max_frontier_calls_per_day": setup.frontier_calls,
        }
    )
    models = raw.setdefault("models", {})
    pricing = raw.setdefault("pricing", {}).setdefault("anthropic", {})
    if setup.cheap_model:
        models["cheap"] = {"provider": "anthropic", "model": setup.cheap_model, "kind": "paid"}
        if setup.cheap_input_price is not None and setup.cheap_output_price is not None:
            pricing[setup.cheap_model] = {
                "input": setup.cheap_input_price,
                "output": setup.cheap_output_price,
            }
    if setup.strong_model:
        models["strong"] = {"provider": "anthropic", "model": setup.strong_model, "kind": "paid"}
        if setup.strong_input_price is not None and setup.strong_output_price is not None:
            pricing[setup.strong_model] = {
                "input": setup.strong_input_price,
                "output": setup.strong_output_price,
            }
    Settings.model_validate(raw)
    return raw


def resolve_candidate_secrets(workspace: WorkspacePaths, setup: SetupInput) -> tuple[str, str]:
    if setup.database_mode not in {"local", "existing"}:
        raise ValueError("Choose either local Docker or an existing PostgreSQL database.")
    database_url = setup.database_url.strip() or _existing_secret(workspace, "DATABASE_URL")
    if setup.database_mode == "local":
        database_url = LOCAL_DATABASE_URL
    api_key = setup.anthropic_api_key.strip() or _existing_secret(workspace, "ANTHROPIC_API_KEY")
    if not database_url:
        raise ValueError("Enter a PostgreSQL database URL or choose local Docker.")
    if not api_key:
        raise ValueError("Enter an Anthropic API key. It is stored only in your local workspace.")
    return database_url, api_key


def start_local_database(workspace: WorkspacePaths) -> None:
    compose = workspace.root / "compose.yaml"
    try:
        result = subprocess.run(
            ["docker", "compose", "-f", str(compose), "up", "-d"],
            cwd=workspace.root,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Docker was not found. Install and start Docker Desktop, or choose an existing database."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Docker did not start PostgreSQL in time. Check Docker Desktop and try again."
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            "Docker could not start PostgreSQL. Make sure Docker Desktop is running. " + detail
        )


def verify_database(database_url: str, *, attempts: int = 1) -> None:
    last_error: Exception | None = None
    for attempt in range(attempts):
        engine = create_engine(database_url, future=True, connect_args={"connect_timeout": 3})
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except Exception as exc:  # noqa: BLE001 - retry reports the final operational error
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(1)
        finally:
            engine.dispose()
    raise RuntimeError(
        "Could not connect to PostgreSQL. Check the URL, network access, and SSL settings."
    ) from last_error


@contextmanager
def _temporary_database_url(database_url: str) -> Iterator[None]:
    old = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old


def upgrade_database(database_url: str) -> None:
    migration_root = files("research_intel").joinpath("migrations")
    config = Config()
    config.set_main_option("script_location", str(migration_root))
    with _temporary_database_url(database_url):
        command.upgrade(config, "head")


def apply_setup(workspace: WorkspacePaths, setup: SetupInput) -> None:
    """Validate and migrate before persisting any submitted operational values."""
    raw = build_candidate_config(workspace, setup)
    database_url, api_key = resolve_candidate_secrets(workspace, setup)
    if setup.database_mode == "local":
        start_local_database(workspace)
        verify_database(database_url, attempts=30)
    else:
        verify_database(database_url)
    try:
        upgrade_database(database_url)
    except Exception as exc:  # noqa: BLE001 - return a credential-free setup diagnosis
        raise RuntimeError(
            "PostgreSQL connected, but Scholadar could not prepare its schema. "
            "Check that the database user can create tables and extensions."
        ) from exc

    workspace.config_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = workspace.config_file.with_suffix(".yaml.tmp")
    temporary.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    temporary.replace(workspace.config_file)
    update_env_file(
        workspace.env_file,
        {"DATABASE_URL": database_url, "ANTHROPIC_API_KEY": api_key},
    )
