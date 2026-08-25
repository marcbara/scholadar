from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from research_intel.models import Base  # noqa: E402  (import after path setup)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Read DATABASE_URL directly rather than routing it through
# config.set_main_option(): ConfigParser's default interpolation treats a
# literal "%" as the start of an interpolation sequence, so any URL
# containing URL-encoded query parameters (e.g. "%3D") crashes with
# "invalid interpolation syntax" (found via the migration-from-empty-schema
# integration test, which passes a search_path option that way).
_configured_database_url = os.environ.get("DATABASE_URL") or config.get_main_option("sqlalchemy.url")
if not _configured_database_url:
    raise RuntimeError("DATABASE_URL is required to run migrations")
_database_url: str = _configured_database_url

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_database_url, poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
