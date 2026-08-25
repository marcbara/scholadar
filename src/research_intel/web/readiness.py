"""Derived setup state for the local web interface.

Readiness is deliberately computed from the workspace, configuration, secrets,
database connectivity, and Alembic revision.  There is no separate setup flag
that can drift away from reality.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from dotenv import dotenv_values
from sqlalchemy import create_engine

from research_intel.config import load_settings
from research_intel.workspace import WorkspacePaths


@dataclass(frozen=True)
class Readiness:
    workspace: bool
    config: bool
    database_url: bool
    api_key: bool
    database: bool
    migrations: bool
    profile_count: int
    problem: str | None = None

    @property
    def ready(self) -> bool:
        return all(
            (
                self.workspace,
                self.config,
                self.database_url,
                self.api_key,
                self.database,
                self.migrations,
            )
        )


def _expected_revision() -> str:
    migration_root = files("research_intel").joinpath("migrations")
    config = Config()
    config.set_main_option("script_location", str(migration_root))
    return ScriptDirectory.from_config(config).get_current_head() or ""


def inspect_readiness(workspace: WorkspacePaths, *, check_database: bool = True) -> Readiness:
    values = dotenv_values(workspace.env_file) if workspace.env_file.is_file() else {}
    database_url = str(values.get("DATABASE_URL") or "").strip()
    api_key = str(values.get("ANTHROPIC_API_KEY") or "").strip()
    config_ok = False
    problem: str | None = None
    try:
        load_settings(workspace.config_file)
        config_ok = True
    except Exception as exc:  # noqa: BLE001 - readiness turns failures into guidance
        problem = str(exc)

    database_ok = False
    migrations_ok = False
    if check_database and config_ok and database_url:
        engine = create_engine(database_url, future=True, connect_args={"connect_timeout": 3})
        try:
            with engine.connect() as connection:
                context = MigrationContext.configure(connection)
                current = context.get_current_revision()
                database_ok = True
                migrations_ok = current == _expected_revision()
                if not migrations_ok:
                    problem = "The database is connected but its schema is not current."
        except Exception as exc:  # noqa: BLE001 - readiness is a diagnostic boundary
            problem = f"Database connection failed: {exc}"
        finally:
            engine.dispose()
    elif not check_database:
        database_ok = bool(database_url)
        migrations_ok = bool(database_url)

    profile_count = len(list(workspace.profiles_dir.glob("*.yaml"))) if workspace.profiles_dir.is_dir() else 0
    return Readiness(
        workspace=workspace.is_initialized,
        config=config_ok,
        database_url=bool(database_url),
        api_key=bool(api_key),
        database=database_ok,
        migrations=migrations_ok,
        profile_count=profile_count,
        problem=problem,
    )
