"""Integration tests require a dedicated real PostgreSQL database.

Each test truncates all tables before running so tests are independent and
re-runnable.

SAFETY: the `engine` fixture must never fall back to
`DATABASE_URL` — that is the operational database, and this fixture runs
destructive TRUNCATEs before every test. `TEST_DATABASE_URL` is required and
must be explicitly different from `DATABASE_URL` (a dedicated test database
or schema), so a copy-pasted `.env` cannot silently point both at the same
project.

The validation below is deliberately inside the `engine` fixture, not at
module level: conftest.py is imported by
pytest during collection for every test in the directory tree regardless of
markers, so a module-level `raise` here would break plain `pytest` (unit
tests only, no TEST_DATABASE_URL) before marker-based deselection ever runs.
Keeping it in the fixture means it only executes when a selected test
actually requests `engine` — i.e. only when an integration test runs.
"""

from __future__ import annotations

import os

import pytest
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

load_dotenv()


@pytest.fixture(scope="session")
def engine():
    test_url = os.environ.get("TEST_DATABASE_URL")
    operational_url = os.environ.get("DATABASE_URL")

    if not test_url:
        raise RuntimeError(
            "TEST_DATABASE_URL is required to run integration tests (never falls back to "
            "DATABASE_URL — that would risk truncating the operational database). Point it "
            "at a dedicated Neon branch/database or a disposable schema, e.g.:\n"
            "  TEST_DATABASE_URL=postgresql+psycopg://...@.../research_intel_test?sslmode=require"
        )
    if operational_url and test_url == operational_url:
        raise RuntimeError(
            "TEST_DATABASE_URL must not equal DATABASE_URL — running integration tests "
            "against the operational database would truncate real data. Use a separate "
            "Neon branch/database or schema for tests."
        )

    eng = create_engine(test_url, future=True, connect_args={"connect_timeout": 10})
    # Second, defense-in-depth safety check against the LIVE connection: refuse
    # to run destructive fixtures against anything that isn't explicitly named
    # as a test database, even if TEST_DATABASE_URL was set to something
    # unexpected (e.g. a typo that happens to resolve).
    try:
        with eng.connect() as conn:
            db_name = conn.execute(text("SELECT current_database()")).scalar_one()
    except OperationalError:
        eng.dispose()
        raise RuntimeError(
            "Could not connect to TEST_DATABASE_URL. Connection details are hidden; "
            "check network access and the dedicated test credential."
        ) from None
    if "test" not in db_name.lower():
        raise RuntimeError(
            f"Refusing to run destructive integration tests against database "
            f"'{db_name}' — its name does not contain 'test'. Point TEST_DATABASE_URL "
            "at a database/branch whose name makes it obviously disposable."
        )
    yield eng
    eng.dispose()


@pytest.fixture
def session_factory(engine):
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                # No RESTART IDENTITY: the least-privilege test role doesn't
                # own the sequences (only DML grants), and tests don't
                # depend on specific ID values — only counts/relationships.
                # Historical analysis tables remain in deployed schemas because
                # migrations are immutable. Truncate them too, even though no
                # active service writes them.
                "TRUNCATE TABLE idea_seed_sources, idea_seeds, findings, "
                "paper_profile_assessments, paper_digests, research_profile_anchor_papers, "
                "idea_feedback, paper_feedback, profile_reference_papers, profile_checkpoints, "
                "research_profile_versions, research_profiles, "
                "llm_calls, normalization_attempts, duplicate_candidates, "
                "paper_topics, paper_authors, citations, paper_sources, source_records, "
                "paper_analysis_attempts, paper_transfer_candidates, paper_domain_objects, "
                "paper_analyses, domain_object_aliases, domain_objects, "
                "authors, papers, runs CASCADE"
            )
        )
    return factory
