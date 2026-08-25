"""Apply the complete Alembic history to an empty PostgreSQL schema.

The test uses real DDL in a throwaway schema inside TEST_DATABASE_URL and drops
the schema afterwards.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
# Keep this stable: the dedicated test role is provisioned for this schema.
SCHEMA_NAME = "phase0_migration_check"

_EXPECTED_TABLES = {
    "runs",
    "papers",
    "source_records",
    "normalization_attempts",
    "paper_sources",
    "duplicate_candidates",
    "authors",
    "paper_authors",
    "citations",
    "paper_topics",
    "llm_calls",
    "alembic_version",
    # Historical analysis tables (0002)
    "paper_analyses",
    "paper_analysis_attempts",
    "paper_transfer_candidates",
    "domain_objects",
    "domain_object_aliases",
    "paper_domain_objects",
    # Full-text recovery (0003)
    "paper_documents",
    "paper_document_fetch_attempts",
    "paper_document_pages",
    "paper_analysis_evidence",
    "paper_evidence_candidates",
    # Configurable radar (0006)
    "research_profiles",
    "research_profile_versions",
    "research_profile_anchor_papers",
    "paper_digests",
    "paper_profile_assessments",
    "findings",
    "idea_seeds",
    "idea_seed_sources",
    # `run` command checkpoints and reference corpus (0007)
    "profile_reference_papers",
    "profile_checkpoints",
}


def _with_search_path(url: str, schema: str) -> str:
    """Append a libpq `options=-csearch_path=<schema>` query parameter so
    every unqualified DDL/DML statement in the migration lands in the
    throwaway schema instead of `public`."""
    parts = urlsplit(url)
    separator = "&" if parts.query else ""
    new_query = f"{parts.query}{separator}options=-csearch_path%3D{schema}"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def test_migration_applies_cleanly_to_empty_schema(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA_NAME} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {SCHEMA_NAME}"))

    try:
        # engine.url stringifies with the password masked as "***" by
        # default — render_as_string(hide_password=False) is required to
        # get a connection string that actually authenticates.
        scoped_url = _with_search_path(engine.url.render_as_string(hide_password=False), SCHEMA_NAME)
        env = os.environ.copy()
        env["DATABASE_URL"] = scoped_url

        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (
            f"alembic upgrade head failed against an empty schema:\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )

        with engine.begin() as conn:
            tables = set(
                conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": SCHEMA_NAME},
                ).scalars().all()
            )
        assert _EXPECTED_TABLES <= tables
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA_NAME} CASCADE"))
