"""Real-PostgreSQL tests for ingestion invariants.

Covers idempotency, revision semantics, failure recovery, the three-transaction
protocol, and conservative deduplication.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from research_intel.ingest.pipeline import ingest_record, retry_failed_records
from research_intel.models.enums import NormalizationStatus, RunStatus
from research_intel.models.paper import (
    Author,
    Citation,
    DuplicateCandidate,
    NormalizationAttempt,
    Paper,
    PaperAuthor,
    PaperSource,
    PaperTopic,
    SourceRecord,
)
from research_intel.models.run import Run
from research_intel.sources.base import RawRecord
from research_intel.sources.openalex import OpenAlexAdapter

pytestmark = pytest.mark.integration


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _raw(native_id: str, payload: dict, source: str = "openalex") -> RawRecord:
    return RawRecord(
        source=source,
        source_native_id=native_id,
        retrieved_at=datetime.now(UTC),
        payload=payload,
        metadata_hash=_hash(payload),
    )


def _openalex_work(work_id: str, **overrides) -> dict:
    base = {
        "id": f"https://openalex.org/{work_id}",
        "title": "A Paper About Optimization",
        "display_name": "A Paper About Optimization",
        "doi": None,
        "publication_date": "2025-01-15",
        "ids": {"openalex": f"https://openalex.org/{work_id}"},
        "primary_location": None,
        "authorships": [
            {"author": {"id": "https://openalex.org/A1", "display_name": "Ada Researcher"}}
        ],
        "topics": [{"display_name": "Optimization", "score": 0.9}],
        "referenced_works": [],
        "cited_by_count": 0,
        "abstract_inverted_index": None,
    }
    base.update(overrides)
    return base


@pytest.fixture
def adapter() -> OpenAlexAdapter:
    return OpenAlexAdapter(mailto="test@example.com")


@pytest.fixture
def run_id(session_factory) -> int:
    with session_factory() as session:
        run = Run(kind="ingest", config_hash="test-hash", status=RunStatus.RUNNING.value)
        session.add(run)
        session.commit()
        return run.id


def test_ingest_populates_canonical_tables(session_factory, adapter, run_id) -> None:
    raw = _raw("W1000001", _openalex_work("W1000001"))
    outcome = ingest_record(session_factory, adapter, raw, run_id)

    assert outcome.status == "normalized"
    with session_factory() as session:
        paper = session.get(Paper, outcome.paper_id)
        assert paper is not None
        assert paper.title == "A Paper About Optimization"
        assert paper.ingestion_status == "normalized"

        authors = session.execute(select(Author)).scalars().all()
        assert len(authors) == 1
        assert authors[0].display_name == "Ada Researcher"

        paper_authors = session.execute(select(PaperAuthor)).scalars().all()
        assert len(paper_authors) == 1

        topics = session.execute(select(PaperTopic)).scalars().all()
        assert len(topics) == 1

        source_link = session.execute(select(PaperSource)).scalars().first()
        assert source_link is not None
        assert source_link.paper_id == paper.id


def test_idempotent_reingest_same_batch(session_factory, adapter, run_id) -> None:
    payload = _openalex_work("W1000002")
    raw = _raw("W1000002", payload)

    ingest_record(session_factory, adapter, raw, run_id)
    ingest_record(session_factory, adapter, raw, run_id)  # exact same revision again

    with session_factory() as session:
        assert len(session.execute(select(SourceRecord)).scalars().all()) == 1
        assert len(session.execute(select(Paper)).scalars().all()) == 1
        assert len(session.execute(select(PaperSource)).scalars().all()) == 1


def test_same_hash_reingest_is_a_no_op(session_factory, adapter, run_id) -> None:
    payload = _openalex_work("W1000003")
    raw = _raw("W1000003", payload)

    first = ingest_record(session_factory, adapter, raw, run_id)
    second = ingest_record(session_factory, adapter, raw, run_id)

    assert first.status == "normalized"
    assert second.status == "staged_only"
    with session_factory() as session:
        attempts = session.execute(select(NormalizationAttempt)).scalars().all()
        assert len(attempts) == 1  # normalization work was NOT repeated


def test_new_hash_creates_new_revision_and_updates_canonical(session_factory, adapter, run_id) -> None:
    payload_v1 = _openalex_work("W1000004", cited_by_count=1)
    ingest_record(session_factory, adapter, _raw("W1000004", payload_v1), run_id)

    payload_v2 = _openalex_work("W1000004", cited_by_count=42)
    outcome_v2 = ingest_record(session_factory, adapter, _raw("W1000004", payload_v2), run_id)

    assert outcome_v2.status == "normalized"
    with session_factory() as session:
        records = session.execute(
            select(SourceRecord).where(SourceRecord.source_native_id == "W1000004")
        ).scalars().all()
        assert len(records) == 2  # two distinct revisions staged

        papers = session.execute(select(Paper)).scalars().all()
        assert len(papers) == 1  # still one canonical paper
        assert papers[0].cited_by_count == 42  # newest revision wins

        link = session.execute(select(PaperSource)).scalars().first()
        assert link.latest_record_id == records[-1].id


def test_malformed_record_marked_failed_and_retryable(session_factory, run_id) -> None:
    class BrokenAdapter:
        name = "openalex"

        def normalize(self, record: RawRecord):
            if record.payload.get("broken"):
                raise KeyError("simulated normalizer bug")
            return OpenAlexAdapter(mailto="x@example.com").normalize(record)

    broken_adapter = BrokenAdapter()
    raw = _raw("W1000005", {"broken": True, "id": "https://openalex.org/W1000005"})

    outcome = ingest_record(session_factory, broken_adapter, raw, run_id)
    assert outcome.status == "failed"
    assert "simulated normalizer bug" in outcome.error

    with session_factory() as session:
        record = session.get(SourceRecord, outcome.source_record_id)
        assert record is not None
        assert record.normalization_status == NormalizationStatus.FAILED.value
        assert record.raw_metadata == {"broken": True, "id": "https://openalex.org/W1000005"}
        # the run running this record is marked incomplete, never silently 'completed'
        run = session.get(Run, run_id)
        assert run.status == RunStatus.INCOMPLETE.value

    # fix the normalizer bug and retry — the SAME payload is re-read from
    # staging, never re-fetched from the network
    good_adapter = OpenAlexAdapter(mailto="x@example.com")

    class FixedAdapter:
        name = "openalex"

        def normalize(self, record: RawRecord):
            return good_adapter.normalize(record)

    outcomes = retry_failed_records(session_factory, FixedAdapter(), run_id)
    assert len(outcomes) == 1
    assert outcomes[0].status == "normalized"  # retry succeeded once the bug was fixed

    with session_factory() as session:
        record = session.get(SourceRecord, outcome.source_record_id)
        assert record.normalization_status == NormalizationStatus.NORMALIZED.value
        assert record.normalization_error is None  # cleared on success

        attempts = session.execute(
            select(NormalizationAttempt).where(
                NormalizationAttempt.source_record_id == outcome.source_record_id
            )
        ).scalars().all()
        assert len(attempts) == 2  # original failure + successful retry, BOTH recorded
        assert {a.status for a in attempts} == {"failed", "normalized"}


def test_reingesting_same_failed_revision_retries_automatically(session_factory, run_id) -> None:
    class BrokenAdapter:
        name = "openalex"

        def normalize(self, record: RawRecord):
            raise KeyError("normalizer bug")

    raw = _raw("W1000005B", _openalex_work("W1000005B"))
    failed = ingest_record(session_factory, BrokenAdapter(), raw, run_id)
    assert failed.status == "failed"

    # `ingest-manifest` fetches then calls ingest_record again. An exact-hash
    # failed row must therefore retry through TX2 rather than being reported
    # as an idempotent normalized no-op.
    retried = ingest_record(
        session_factory, OpenAlexAdapter(mailto="x@example.com"), raw, run_id
    )

    assert retried.status == "normalized"
    assert retried.source_record_id == failed.source_record_id

    with session_factory() as session:
        attempts = session.execute(
            select(NormalizationAttempt).where(
                NormalizationAttempt.source_record_id == failed.source_record_id
            )
        ).scalars().all()
        assert [attempt.status for attempt in attempts] == ["failed", "normalized"]


def test_strong_identifier_match_merges_across_records(session_factory, adapter, run_id) -> None:
    shared_doi_a = _openalex_work("W2000001", doi="https://doi.org/10.1000/shared")
    shared_doi_b = _openalex_work("W2000002", doi="https://doi.org/10.1000/shared")

    outcome_a = ingest_record(session_factory, adapter, _raw("W2000001", shared_doi_a), run_id)
    outcome_b = ingest_record(session_factory, adapter, _raw("W2000002", shared_doi_b), run_id)

    assert outcome_a.paper_id == outcome_b.paper_id  # merged onto one canonical paper
    with session_factory() as session:
        assert len(session.execute(select(Paper)).scalars().all()) == 1
        links = session.execute(select(PaperSource)).scalars().all()
        assert len(links) == 2  # two distinct source identities, one paper


def test_fuzzy_title_match_is_recorded_but_not_merged(session_factory, adapter, run_id) -> None:
    paper_a = _openalex_work(
        "W3000001",
        title="Adaptive Large Neighborhood Search for Vehicle Routing",
        display_name="Adaptive Large Neighborhood Search for Vehicle Routing",
        publication_date="2025-06-01",
    )
    paper_b = _openalex_work(
        "W3000002",
        title="Adaptive Large Neighborhood Search for  Vehicle  Routing",  # near-identical, extra spaces
        display_name="Adaptive Large Neighborhood Search for  Vehicle  Routing",
        publication_date="2025-06-15",
    )

    ingest_record(session_factory, adapter, _raw("W3000001", paper_a), run_id)
    ingest_record(session_factory, adapter, _raw("W3000002", paper_b), run_id)

    with session_factory() as session:
        papers = session.execute(select(Paper)).scalars().all()
        assert len(papers) == 2  # NOT auto-merged

        candidates = session.execute(select(DuplicateCandidate)).scalars().all()
        assert len(candidates) == 1
        assert candidates[0].status == "open"
        assert candidates[0].match_method == "title_year_fuzzy"


def test_distinct_papers_do_not_generate_duplicate_candidates(session_factory, adapter, run_id) -> None:
    paper_a = _openalex_work("W4000001", title="Metaheuristics for Bin Packing")
    paper_b = _openalex_work("W4000002", title="A Survey of Partial Information Decomposition")

    ingest_record(session_factory, adapter, _raw("W4000001", paper_a), run_id)
    ingest_record(session_factory, adapter, _raw("W4000002", paper_b), run_id)

    with session_factory() as session:
        candidates = session.execute(select(DuplicateCandidate)).scalars().all()
        assert len(candidates) == 0


def test_citations_are_persisted_and_resolved_when_target_exists(session_factory, adapter, run_id) -> None:
    # ingest the cited paper FIRST so resolution can succeed on the second call
    cited = _openalex_work("W5000001", title="Foundational Result")
    outcome_cited = ingest_record(session_factory, adapter, _raw("W5000001", cited), run_id)

    citing = _openalex_work(
        "W5000002",
        title="Building on the Foundational Result",
        referenced_works=["https://openalex.org/W5000001", "https://openalex.org/W9999999"],
    )
    outcome_citing = ingest_record(session_factory, adapter, _raw("W5000002", citing), run_id)

    with session_factory() as session:
        citations = session.execute(
            select(Citation).where(Citation.citing_paper_id == outcome_citing.paper_id)
        ).scalars().all()
        by_target = {c.cited_openalex_id: c for c in citations}
        assert len(citations) == 2
        # resolved: the cited paper was already in the corpus
        assert by_target["W5000001"].cited_paper_id == outcome_cited.paper_id
        # unresolved: W9999999 was never ingested — edge persists with a null target
        assert by_target["W9999999"].cited_paper_id is None


def test_revision_of_same_source_reconciles_authors_and_topics(session_factory, adapter, run_id) -> None:
    v1 = _openalex_work(
        "W6000001",
        cited_by_count=1,
        authorships=[
            {"author": {"id": "https://openalex.org/A1", "display_name": "Ada Researcher"}},
            {"author": {"display_name": "Anonymous Coauthor"}},  # no external id
        ],
        topics=[{"display_name": "Optimization", "score": 0.9}, {"display_name": "Routing", "score": 0.5}],
    )
    outcome_v1 = ingest_record(session_factory, adapter, _raw("W6000001", v1), run_id)

    # revision: same anonymous author re-appears (must NOT duplicate), one
    # topic is dropped (Routing), one topic's score changes (Optimization)
    v2 = _openalex_work(
        "W6000001",
        cited_by_count=2,
        authorships=[
            {"author": {"id": "https://openalex.org/A1", "display_name": "Ada Researcher"}},
            {"author": {"display_name": "Anonymous Coauthor"}},
        ],
        topics=[{"display_name": "Optimization", "score": 0.99}],
    )
    outcome_v2 = ingest_record(session_factory, adapter, _raw("W6000001", v2), run_id)
    assert outcome_v2.paper_id == outcome_v1.paper_id

    with session_factory() as session:
        authors = session.execute(
            select(Author)
            .join(PaperAuthor, PaperAuthor.author_id == Author.id)
            .where(PaperAuthor.paper_id == outcome_v1.paper_id)
        ).scalars().all()
        assert {a.display_name for a in authors} == {"Ada Researcher", "Anonymous Coauthor"}
        assert len(authors) == 2  # anonymous coauthor was NOT duplicated on revision

        topics = session.execute(
            select(PaperTopic).where(PaperTopic.paper_id == outcome_v1.paper_id)
        ).scalars().all()
        assert len(topics) == 1  # "Routing" was removed on revision
        assert topics[0].topic == "Optimization"
        assert topics[0].score == pytest.approx(0.99)  # score updated, newest wins


def test_conflicting_strong_identifiers_are_not_silently_merged(session_factory, adapter, run_id) -> None:
    paper_a = _openalex_work("W7000001", doi="https://doi.org/10.1000/paper-a")
    paper_b = _openalex_work("W7000002", doi="https://doi.org/10.1000/paper-b")
    outcome_a = ingest_record(session_factory, adapter, _raw("W7000001", paper_a), run_id)
    outcome_b = ingest_record(session_factory, adapter, _raw("W7000002", paper_b), run_id)
    assert outcome_a.paper_id != outcome_b.paper_id

    # a THIRD record whose DOI matches paper_a but whose arXiv id matches paper_b
    with session_factory() as session:
        pb = session.get(Paper, outcome_b.paper_id)
        pb.arxiv_id = "2501.99999"
        session.commit()

    conflicting = _openalex_work(
        "W7000003",
        doi="https://doi.org/10.1000/paper-a",
        ids={"openalex": "https://openalex.org/W7000003", "arxiv": "2501.99999"},
    )
    outcome_c = ingest_record(session_factory, adapter, _raw("W7000003", conflicting), run_id)

    with session_factory() as session:
        # NOT silently merged onto either paper_a or paper_b
        assert outcome_c.paper_id not in (outcome_a.paper_id, outcome_b.paper_id)

        candidates = session.execute(
            select(DuplicateCandidate).where(
                DuplicateCandidate.match_method == "conflicting_strong_identifiers"
            )
        ).scalars().all()
        assert len(candidates) == 2  # conflict recorded against BOTH paper_a and paper_b
        assert all(c.status == "open" for c in candidates)


def test_mid_normalization_db_failure_rolls_back_cleanly(session_factory, adapter, run_id, monkeypatch) -> None:
    """Proves TX2's rollback is real: a failure AFTER some rows have already
    been flushed within the still-open transaction must leave no orphaned
    Paper or Author rows."""
    import research_intel.ingest.pipeline as pipeline_module
    from research_intel.models.paper import Paper as PaperModel

    real_upsert = pipeline_module.upsert_canonical_paper

    def _upsert_then_explode(session, **kwargs):
        paper = real_upsert(session, **kwargs)
        session.flush()  # sends the INSERT to Postgres within the open transaction
        assert paper.id is not None  # proves the row really was flushed, not just staged in-memory
        raise RuntimeError("simulated mid-transaction failure after a real flush")

    monkeypatch.setattr(pipeline_module, "upsert_canonical_paper", _upsert_then_explode)

    work = _openalex_work("W8000001")
    outcome = ingest_record(session_factory, adapter, _raw("W8000001", work), run_id)
    assert outcome.status == "failed"
    assert "simulated mid-transaction failure" in outcome.error

    with session_factory() as session:
        # the flushed-but-not-committed Paper row must not exist after rollback
        papers = session.execute(select(PaperModel)).scalars().all()
        assert papers == []
        record = session.get(SourceRecord, outcome.source_record_id)
        assert record.normalization_status == NormalizationStatus.FAILED.value
        assert record.paper_id is None


def test_conflict_decision_persists_across_a_later_revision(session_factory, adapter, run_id) -> None:
    """A conflict decision must continue governing later source revisions."""
    paper_a = _openalex_work("W9000001", doi="https://doi.org/10.1000/paper-a")
    paper_b = _openalex_work("W9000002", doi="https://doi.org/10.1000/paper-b")
    ingest_record(session_factory, adapter, _raw("W9000001", paper_a), run_id)
    outcome_b = ingest_record(session_factory, adapter, _raw("W9000002", paper_b), run_id)

    with session_factory() as session:
        pb = session.get(Paper, outcome_b.paper_id)
        pb.arxiv_id = "2501.88888"
        session.commit()

    conflicting_v1 = _openalex_work(
        "W9000003",
        doi="https://doi.org/10.1000/paper-a",
        ids={"openalex": "https://openalex.org/W9000003", "arxiv": "2501.88888"},
    )
    outcome_c1 = ingest_record(session_factory, adapter, _raw("W9000003", conflicting_v1), run_id)
    with session_factory() as session:
        conflict_paper = session.get(Paper, outcome_c1.paper_id)
        assert conflict_paper.doi is None  # suppressed on first detection

    # a CHANGED-HASH revision of the SAME source record — same disputed
    # identifiers reasserted. Before the fix, this went through the
    # existing-source-link path, which blindly re-populated paper.doi and
    # reproduced the unique-index collision the conflict path was avoiding.
    conflicting_v2 = _openalex_work(
        "W9000003",
        doi="https://doi.org/10.1000/paper-a",
        ids={"openalex": "https://openalex.org/W9000003", "arxiv": "2501.88888"},
        cited_by_count=5,  # forces a new metadata_hash so this is a genuine revision
    )
    outcome_c2 = ingest_record(session_factory, adapter, _raw("W9000003", conflicting_v2), run_id)
    assert outcome_c2.status == "normalized"  # must NOT fail with a unique-index violation
    assert outcome_c2.paper_id == outcome_c1.paper_id

    with session_factory() as session:
        conflict_paper = session.get(Paper, outcome_c2.paper_id)
        assert conflict_paper.doi is None  # still suppressed on revision
        assert conflict_paper.arxiv_id is None
        assert conflict_paper.cited_by_count == 5  # the revision's other data DID apply


def test_revision_of_one_source_preserves_relationships_from_another_source(
    session_factory, adapter, run_id
) -> None:
    """Revising source A must not delete relationships asserted only by source B.

    Simulates two
    sources (two distinct OpenAlex native ids, same DOI, merged via strong
    identifier) each contributing a different author, then revises only
    source A and checks source B's author survives."""
    author_a = {"author": {"id": "https://openalex.org/A_FROM_SOURCE_A", "display_name": "Author From Source A"}}
    author_b = {"author": {"id": "https://openalex.org/B_FROM_SOURCE_B", "display_name": "Author From Source B"}}
    source_a_v1 = _openalex_work(
        "WA000001",
        doi="https://doi.org/10.1000/shared-paper",
        authorships=[author_a],
        topics=[{"display_name": "Topic From Source A", "score": 0.9}],
    )
    outcome_a = ingest_record(session_factory, adapter, _raw("WA000001", source_a_v1), run_id)

    source_b = _openalex_work(
        "WB000001",
        doi="https://doi.org/10.1000/shared-paper",
        authorships=[author_b],
        topics=[{"display_name": "Topic From Source B", "score": 0.8}],
    )
    outcome_b = ingest_record(session_factory, adapter, _raw("WB000001", source_b), run_id)
    assert outcome_a.paper_id == outcome_b.paper_id  # merged via shared DOI

    with session_factory() as session:
        authors = session.execute(
            select(Author).join(PaperAuthor, PaperAuthor.author_id == Author.id).where(
                PaperAuthor.paper_id == outcome_a.paper_id
            )
        ).scalars().all()
        assert {a.display_name for a in authors} == {"Author From Source A", "Author From Source B"}

    # revise ONLY source A — source B's contribution must survive
    source_a_v2 = _openalex_work(
        "WA000001",
        doi="https://doi.org/10.1000/shared-paper",
        authorships=[author_a],
        topics=[{"display_name": "Topic From Source A", "score": 0.95}],  # score bump forces a revision
    )
    outcome_a2 = ingest_record(session_factory, adapter, _raw("WA000001", source_a_v2), run_id)
    assert outcome_a2.paper_id == outcome_a.paper_id

    with session_factory() as session:
        authors = session.execute(
            select(Author).join(PaperAuthor, PaperAuthor.author_id == Author.id).where(
                PaperAuthor.paper_id == outcome_a.paper_id
            )
        ).scalars().all()
        assert {a.display_name for a in authors} == {
            "Author From Source A",
            "Author From Source B",
        }  # source B's author was NOT deleted by source A's revision

        topics = session.execute(
            select(PaperTopic).where(PaperTopic.paper_id == outcome_a.paper_id)
        ).scalars().all()
        assert {t.topic for t in topics} == {"Topic From Source A", "Topic From Source B"}


def test_revision_introducing_a_conflicting_identifier_is_recorded_not_crashed(
    session_factory, adapter, run_id
) -> None:
    """A revision that introduces a DOI already owned by a
    different paper must be recorded as a conflict, not hit the unique-index
    collision uncaught."""
    paper_a = _openalex_work("WC000001", doi="https://doi.org/10.1000/owned-by-a")
    outcome_a = ingest_record(session_factory, adapter, _raw("WC000001", paper_a), run_id)

    paper_b_v1 = _openalex_work("WC000002", doi=None)
    outcome_b = ingest_record(session_factory, adapter, _raw("WC000002", paper_b_v1), run_id)

    # a REVISION (changed hash) of B's SAME source record now claims A's DOI
    paper_b_v2 = _openalex_work(
        "WC000002", doi="https://doi.org/10.1000/owned-by-a", cited_by_count=9
    )
    outcome_b2 = ingest_record(session_factory, adapter, _raw("WC000002", paper_b_v2), run_id)

    assert outcome_b2.status == "normalized"  # must NOT fail with a unique-index violation
    assert outcome_b2.paper_id == outcome_b.paper_id

    with session_factory() as session:
        paper_b = session.get(Paper, outcome_b.paper_id)
        assert paper_b.doi is None  # the disputed DOI was never set on B
        assert paper_b.cited_by_count == 9  # the rest of the revision's data DID apply

        candidates = session.execute(
            select(DuplicateCandidate).where(
                DuplicateCandidate.match_method == "conflicting_strong_identifiers"
            )
        ).scalars().all()
        assert len(candidates) == 1
        pair = {candidates[0].paper_a_id, candidates[0].paper_b_id}
        assert pair == {outcome_a.paper_id, outcome_b.paper_id}


def test_disputed_identifier_stays_suppressed_after_resolution_status_changes(
    session_factory, adapter, run_id
) -> None:
    """Suppression must not depend on duplicate_candidates staying `open`.

    There is no merge/reassignment operation that makes restoring an identifier safe just
    because a human (or future tooling) flipped the status."""
    paper_a = _openalex_work("WD000001", doi="https://doi.org/10.1000/status-test")
    ingest_record(session_factory, adapter, _raw("WD000001", paper_a), run_id)

    paper_b_v1 = _openalex_work("WD000002", doi=None)
    outcome_b = ingest_record(session_factory, adapter, _raw("WD000002", paper_b_v1), run_id)
    paper_b_v2 = _openalex_work("WD000002", doi="https://doi.org/10.1000/status-test", cited_by_count=1)
    ingest_record(session_factory, adapter, _raw("WD000002", paper_b_v2), run_id)

    with session_factory() as session:
        candidate = session.execute(
            select(DuplicateCandidate).where(
                DuplicateCandidate.match_method == "conflicting_strong_identifiers"
            )
        ).scalars().one()
        candidate.status = "confirmed"  # simulate a human/future-tooling resolution
        session.commit()

    # another revision, same disputed DOI — must STILL be suppressed
    paper_b_v3 = _openalex_work("WD000002", doi="https://doi.org/10.1000/status-test", cited_by_count=2)
    outcome_b3 = ingest_record(session_factory, adapter, _raw("WD000002", paper_b_v3), run_id)
    assert outcome_b3.status == "normalized"

    with session_factory() as session:
        paper_b = session.get(Paper, outcome_b.paper_id)
        assert paper_b.doi is None
        assert paper_b.cited_by_count == 2


def test_cross_source_reconciliation_prefers_current_revision_data(
    session_factory, adapter, run_id
) -> None:
    """Another source's re-derived, possibly stale data must not overwrite the
    current revision's fresher
    data for an identical key, regardless of arbitrary SQL query order."""
    shared_topic = {"display_name": "Shared Topic", "score": 0.5}
    source_a = _openalex_work("WE000001", doi="https://doi.org/10.1000/precedence", topics=[shared_topic])
    outcome_a = ingest_record(session_factory, adapter, _raw("WE000001", source_a), run_id)

    source_b_v1 = _openalex_work("WE000002", doi="https://doi.org/10.1000/precedence", topics=[shared_topic])
    outcome_b = ingest_record(session_factory, adapter, _raw("WE000002", source_b_v1), run_id)
    assert outcome_a.paper_id == outcome_b.paper_id

    # revise ONLY source B's score for the SAME topic key
    source_b_v2 = _openalex_work(
        "WE000002",
        doi="https://doi.org/10.1000/precedence",
        topics=[{"display_name": "Shared Topic", "score": 0.99}],
    )
    ingest_record(session_factory, adapter, _raw("WE000002", source_b_v2), run_id)

    with session_factory() as session:
        topic = session.execute(
            select(PaperTopic).where(
                PaperTopic.paper_id == outcome_a.paper_id, PaperTopic.topic == "Shared Topic"
            )
        ).scalars().one()
        # the CURRENT revision's 0.99 must win over source A's re-derived
        # (stale, still 0.5) view of the same topic key
        assert topic.score == pytest.approx(0.99)


def test_citation_backfill_resolves_via_a_later_merged_alternate_source_id(
    session_factory, adapter, run_id
) -> None:
    """Paper.openalex_id only holds the first OpenAlex ID assigned. A citation targeting a different
    OpenAlex native id that later gets merged onto the same paper (via
    strong-identifier match) must still resolve."""
    first_source = _openalex_work("WF000001", doi="https://doi.org/10.1000/backfill-target")
    outcome_target = ingest_record(session_factory, adapter, _raw("WF000001", first_source), run_id)

    citing = _openalex_work(
        "WF000002",
        title="Citing Paper",
        referenced_works=["https://openalex.org/WF000003"],  # not yet in the corpus at all
    )
    outcome_citing = ingest_record(session_factory, adapter, _raw("WF000002", citing), run_id)

    with session_factory() as session:
        citation = session.execute(
            select(Citation).where(Citation.citing_paper_id == outcome_citing.paper_id)
        ).scalars().one()
        assert citation.cited_paper_id is None  # unresolved: WF000003 not ingested yet

    # WF000003 arrives later and merges onto the SAME paper as WF000001 via
    # shared DOI — Paper.openalex_id stays "WF000001" (add-only), but
    # paper_sources now also has WF000003.
    merged_source = _openalex_work("WF000003", doi="https://doi.org/10.1000/backfill-target")
    outcome_merged = ingest_record(session_factory, adapter, _raw("WF000003", merged_source), run_id)
    assert outcome_merged.paper_id == outcome_target.paper_id

    with session_factory() as session:
        citation = session.execute(
            select(Citation).where(Citation.citing_paper_id == outcome_citing.paper_id)
        ).scalars().one()
        assert citation.cited_paper_id == outcome_target.paper_id  # now resolved via paper_sources
