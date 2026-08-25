"""Cross-source reconciliation tests using real OpenAlex and arXiv adapters.

Each stored source must be parsed with its own adapter. These tests exercise two
different payload shapes without making network calls.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from research_intel.ingest.pipeline import ingest_record
from research_intel.models.enums import RunStatus
from research_intel.models.paper import Author, PaperAuthor, PaperTopic
from research_intel.models.run import Run
from research_intel.sources.arxiv import ArxivAdapter
from research_intel.sources.base import RawRecord
from research_intel.sources.openalex import OpenAlexAdapter

pytestmark = pytest.mark.integration


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _openalex_raw(native_id: str, doi: str, **overrides) -> RawRecord:
    payload = {
        "id": f"https://openalex.org/{native_id}",
        "title": "A Paper About Robust Scheduling",
        "display_name": "A Paper About Robust Scheduling",
        "doi": f"https://doi.org/{doi}",
        "publication_date": "2025-01-15",
        "ids": {"openalex": f"https://openalex.org/{native_id}"},
        "primary_location": None,
        "authorships": [
            {"author": {"id": "https://openalex.org/A_OPENALEX", "display_name": "Author From OpenAlex"}}
        ],
        "topics": [{"display_name": "Topic From OpenAlex", "score": 0.9}],
        "referenced_works": [],
        "cited_by_count": 0,
        "abstract_inverted_index": None,
    }
    payload.update(overrides)
    return RawRecord(
        source="openalex",
        source_native_id=native_id,
        retrieved_at=datetime.now(UTC),
        payload=payload,
        metadata_hash=_hash(payload),
    )


def _arxiv_raw(native_id: str, doi: str | None, **overrides) -> RawRecord:
    payload = {
        "id": f"http://arxiv.org/abs/{native_id}v1",
        "title": "A Paper About Robust Scheduling",
        "summary": "We study robust scheduling under uncertainty.",
        "published": "2025-01-10T00:00:00Z",
        "updated": "2025-01-10T00:00:00Z",
        "authors": ["Author From ArXiv"],
        "categories": ["math.OC"],
        "doi": doi,
    }
    payload.update(overrides)
    return RawRecord(
        source="arxiv",
        source_native_id=native_id,
        retrieved_at=datetime.now(UTC),
        payload=payload,
        metadata_hash=_hash(payload),
    )


@pytest.fixture
def registry():
    return {"openalex": OpenAlexAdapter(mailto="test@example.com"), "arxiv": ArxivAdapter()}


@pytest.fixture
def run_id(session_factory) -> int:
    with session_factory() as session:
        run = Run(kind="ingest", config_hash="test-hash", status=RunStatus.RUNNING.value)
        session.add(run)
        session.commit()
        return run.id


def test_merge_across_openalex_and_arxiv_preserves_both_sources_data(
    session_factory, registry, run_id
) -> None:
    shared_doi = "10.1000/multi-adapter-merge"
    openalex_raw = _openalex_raw("WMULTI001", shared_doi)
    arxiv_raw = _arxiv_raw("9999.00001", shared_doi)

    openalex_adapter = registry["openalex"]
    arxiv_adapter = registry["arxiv"]

    outcome_a = ingest_record(session_factory, openalex_adapter, openalex_raw, run_id, adapters=registry)
    outcome_b = ingest_record(session_factory, arxiv_adapter, arxiv_raw, run_id, adapters=registry)

    assert outcome_a.status == "normalized"
    assert outcome_b.status == "normalized"
    assert outcome_a.paper_id == outcome_b.paper_id  # merged via shared DOI

    with session_factory() as session:
        authors = session.execute(
            select(Author).join(PaperAuthor, PaperAuthor.author_id == Author.id).where(
                PaperAuthor.paper_id == outcome_a.paper_id
            )
        ).scalars().all()
        # Both sources' authors must be present. Pre-fix, _gather_cross_source_state
        # would call the CURRENT call's adapter on the OTHER source's payload —
        # e.g. OpenAlexAdapter.normalize() on the arXiv dict, whose "authorships"
        # key doesn't exist, silently producing an EMPTY author list for that
        # source rather than crashing. This assertion would catch that silently
        # dropped data.
        assert {a.display_name for a in authors} == {"Author From OpenAlex", "Author From ArXiv"}

        topics = session.execute(
            select(PaperTopic).where(PaperTopic.paper_id == outcome_a.paper_id)
        ).scalars().all()
        assert {t.topic for t in topics} == {"Topic From OpenAlex", "math.OC"}


def test_arxiv_only_work_merges_via_canonical_datacite_doi(
    session_factory, registry, run_id
) -> None:
    """Real OpenAlex records for arXiv-only works frequently have a
    10.48550/arXiv.<id> DOI but no ids.arxiv, while the Atom feed has the
    arXiv id but no arxiv:doi element. Those two real payload shapes must
    still converge on one canonical paper."""
    arxiv_id = "9999.00003"
    openalex_raw = _openalex_raw("WMULTI003", f"10.48550/arxiv.{arxiv_id}")
    arxiv_raw = _arxiv_raw(arxiv_id, None)

    outcome_a = ingest_record(
        session_factory, registry["openalex"], openalex_raw, run_id, adapters=registry
    )
    outcome_b = ingest_record(
        session_factory, registry["arxiv"], arxiv_raw, run_id, adapters=registry
    )

    assert outcome_a.status == "normalized"
    assert outcome_b.status == "normalized"
    assert outcome_a.paper_id == outcome_b.paper_id


def test_revising_one_source_preserves_the_others_data_across_adapter_types(
    session_factory, registry, run_id
) -> None:
    """Revise only the OpenAlex source and confirm the arXiv contribution survives,
    requiring _gather_cross_source_state to resolve ArxivAdapter (not
    OpenAlexAdapter) when re-deriving the arXiv source's current state."""
    shared_doi = "10.1000/multi-adapter-revision"
    openalex_adapter = registry["openalex"]
    arxiv_adapter = registry["arxiv"]

    outcome_a = ingest_record(
        session_factory, openalex_adapter, _openalex_raw("WMULTI002", shared_doi), run_id, adapters=registry
    )
    ingest_record(
        session_factory, arxiv_adapter, _arxiv_raw("9999.00002", shared_doi), run_id, adapters=registry
    )

    # revise ONLY the OpenAlex source (changed cited_by_count -> new hash)
    revised = ingest_record(
        session_factory,
        openalex_adapter,
        _openalex_raw("WMULTI002", shared_doi, cited_by_count=7),
        run_id,
        adapters=registry,
    )
    assert revised.status == "normalized"
    assert revised.paper_id == outcome_a.paper_id

    with session_factory() as session:
        authors = session.execute(
            select(Author).join(PaperAuthor, PaperAuthor.author_id == Author.id).where(
                PaperAuthor.paper_id == outcome_a.paper_id
            )
        ).scalars().all()
        assert {a.display_name for a in authors} == {"Author From OpenAlex", "Author From ArXiv"}
