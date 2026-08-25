"""Canonical upsert from a NormalizedPaper into a Paper and relationships.

Identifiers are add-only. Mutable fields follow newest-revision-wins, and
`Paper.updated_at` advances whenever a scalar or relationship changes.

For authors, topics, and citations, when this call revises a source already
linked to the paper, the incoming relationships are
reconciled against the UNION of this source's current data and every OTHER
source's current data (re-derived from each other source's stored raw
payload) — never just this source's list in isolation. That is what makes
"replace" safe: revising source A can never delete a relationship that only
source B currently asserts, because B's current assertions are recomputed
and included in the desired set every time.

Re-deriving another source's current view needs the adapter for that source's
payload shape, not necessarily the adapter handling the current call. A paper
merged from OpenAlex and arXiv sources
has payloads in two different shapes (JSON vs. Atom XML). `_gather_cross_source_state`
therefore takes an `AdapterRegistry` and looks up each other source's
adapter by `PaperSource.source`, resolved via `sources.base.resolve_adapter`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import and_, not_, or_, select
from sqlalchemy.orm import Session

from research_intel.ingest.deduplicate import (
    find_strong_identifier_matches,
    record_identifier_conflict,
)
from research_intel.models.enums import IngestionStatus
from research_intel.models.paper import (
    Author,
    Citation,
    DuplicateCandidate,
    Paper,
    PaperAuthor,
    PaperSource,
    PaperTopic,
    SourceRecord,
)
from research_intel.sources.base import (
    AdapterRegistry,
    NormalizedAuthor,
    NormalizedPaper,
    NormalizedTopic,
    RawRecord,
    resolve_adapter,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _identifier_is_disputed(
    session: Session, paper_id: int, *, doi: str | None = None, arxiv_id: str | None = None
) -> bool:
    """True if `doi`/`arxiv_id` was previously suppressed on THIS paper by a
    recorded conflicting-strong-identifiers decision. Consulted on every
    revision, not just at the moment the conflict was first detected — a
    conflict decision must persist and keep governing later revisions of the
    same source record, or the disputed identifier can be silently restored
    and reproduce the unique-index collision it was meant to avoid.

    Deliberately not filtered by `status == "open"`: there is no code path
    that merges papers or reassigns
    identifiers when a human flips a duplicate_candidates row to `confirmed`
    or `rejected` — a mere status change doesn't make restoring the disputed
    identifier safe, since the OTHER paper in the pair still legitimately
    owns it either way. Suppression must survive every resolution status
    until an actual merge/reassignment feature exists to act on it.
    """
    if doi is None and arxiv_id is None:
        return False
    rows = session.execute(
        select(DuplicateCandidate).where(
            DuplicateCandidate.match_method == "conflicting_strong_identifiers",
            or_(
                DuplicateCandidate.paper_a_id == paper_id,
                DuplicateCandidate.paper_b_id == paper_id,
            ),
        )
    ).scalars().all()
    for row in rows:
        evidence = row.evidence or {}
        if evidence.get("suppressed_on_paper_id") != paper_id:
            continue  # this row's disputed identifiers belong to the OTHER paper in the pair
        if doi is not None and evidence.get("disputed_doi") == doi:
            return True
        if arxiv_id is not None and evidence.get("disputed_arxiv_id") == arxiv_id:
            return True
    return False


def _try_set_identifier(session: Session, paper: Paper, field_name: str, value: str | None) -> bool:
    """Add-only sets `doi`/`arxiv_id` on `paper` if currently unset — but
    first re-runs strong-identifier dedup and disputed-identifier suppression,
    exactly like initial ingestion. A revision introducing an identifier that
    already belongs to a different paper must be recorded as a conflict rather
    than hitting a unique-index collision. Returns True
    if the field was actually set (used to drive `Paper.updated_at`)."""
    if getattr(paper, field_name) is not None or not value:
        return False

    if _identifier_is_disputed(session, paper.id, **{field_name: value}):
        return False

    owner = session.execute(
        select(Paper).where(
            Paper.is_duplicate_of.is_(None),
            Paper.id != paper.id,
            getattr(Paper, field_name) == value,
        )
    ).scalars().first()
    if owner is not None:
        record_identifier_conflict(
            session,
            paper,
            [owner],
            disputed_doi=value if field_name == "doi" else None,
            disputed_arxiv_id=value if field_name == "arxiv_id" else None,
        )
        return False

    setattr(paper, field_name, value)
    return True


def _reconcile_identifiers_and_mutable_fields(
    session: Session, paper: Paper, normalized: NormalizedPaper
) -> bool:
    """Return True if any identifier or mutable scalar field changed."""
    changed = False
    if _try_set_identifier(session, paper, "doi", normalized.doi):
        changed = True
    if _try_set_identifier(session, paper, "arxiv_id", normalized.arxiv_id):
        changed = True
    if paper.openalex_id is None and normalized.openalex_id:
        paper.openalex_id = normalized.openalex_id
        changed = True

    # mutable fields: newest revision wins when the new value is present
    if normalized.title and paper.title != normalized.title:
        paper.title = normalized.title
        changed = True
    if normalized.cited_by_count is not None and paper.cited_by_count != normalized.cited_by_count:
        paper.cited_by_count = normalized.cited_by_count
        changed = True
    if normalized.abstract and paper.abstract != normalized.abstract:
        paper.abstract = normalized.abstract
        changed = True
    if normalized.venue and paper.venue != normalized.venue:
        paper.venue = normalized.venue
        changed = True
    if (
        normalized.publication_date is not None
        and paper.publication_date != normalized.publication_date
    ):
        paper.publication_date = normalized.publication_date
        changed = True
    return changed


def _gather_cross_source_state(
    session: Session,
    adapters: AdapterRegistry,
    paper_id: int,
    exclude_source: str,
    exclude_source_native_id: str,
) -> tuple[list[NormalizedAuthor], list[NormalizedTopic], list[str]]:
    """Re-derives what every OTHER paper_sources row for this paper CURRENTLY
    asserts, from each one's stored raw payload — see module docstring. Used
    only for same-source revisions (replace=True): the union of this
    source's incoming data and every other source's current data is what
    gets reconciled, so revising one source can never delete another
    source's contribution. Each other source's OWN adapter is resolved from
    `adapters` — never assumes the current call's
    adapter fits every source's payload shape."""
    other_links = session.execute(
        select(PaperSource).where(
            PaperSource.paper_id == paper_id,
            not_(
                and_(
                    PaperSource.source == exclude_source,
                    PaperSource.source_native_id == exclude_source_native_id,
                )
            ),
        )
    ).scalars().all()

    authors: list[NormalizedAuthor] = []
    topics: list[NormalizedTopic] = []
    referenced_ids: list[str] = []
    for link in other_links:
        record = session.get(SourceRecord, link.latest_record_id)
        if record is None:
            continue
        raw = RawRecord(
            source=record.source,
            source_native_id=record.source_native_id,
            retrieved_at=record.retrieved_at,
            payload=record.raw_metadata,
            metadata_hash=record.metadata_hash,
            schema_version=record.schema_version,
        )
        other_adapter = resolve_adapter(adapters, record.source)
        other_normalized = other_adapter.normalize(raw)
        authors.extend(other_normalized.authors)
        topics.extend(other_normalized.topics)
        referenced_ids.extend(other_normalized.referenced_ids)
    return authors, topics, referenced_ids


def _find_or_create_author(
    session: Session, paper_id: int, normalized_author: NormalizedAuthor
) -> Author:
    if normalized_author.openalex_id:
        author = session.execute(
            select(Author).where(Author.openalex_id == normalized_author.openalex_id)
        ).scalars().first()
        if author is not None:
            if normalized_author.display_name and author.display_name != normalized_author.display_name:
                author.display_name = normalized_author.display_name
            if normalized_author.orcid and author.orcid != normalized_author.orcid:
                author.orcid = normalized_author.orcid
            return author
        author = Author(
            display_name=normalized_author.display_name,
            openalex_id=normalized_author.openalex_id,
            orcid=normalized_author.orcid,
        )
        session.add(author)
        session.flush()
        return author

    # Anonymous-author identity is scoped to this paper by display name, so
    # re-normalizing a source does not create duplicate rows. It is deliberately
    # not a global identity.
    existing = session.execute(
        select(Author)
        .join(PaperAuthor, PaperAuthor.author_id == Author.id)
        .where(
            PaperAuthor.paper_id == paper_id,
            Author.display_name == normalized_author.display_name,
            Author.openalex_id.is_(None),
        )
    ).scalars().first()
    if existing is not None:
        return existing

    author = Author(
        display_name=normalized_author.display_name,
        openalex_id=None,
        orcid=normalized_author.orcid,
    )
    session.add(author)
    session.flush()
    return author


def _reconcile_authors(
    session: Session, paper: Paper, authors: list[NormalizedAuthor], replace: bool
) -> bool:
    changed = False
    desired: list[tuple[Author, int | None]] = [
        (_find_or_create_author(session, paper.id, a), a.position) for a in authors
    ]
    desired_ids = {author.id for author, _ in desired}

    if replace:
        existing_links = session.execute(
            select(PaperAuthor).where(PaperAuthor.paper_id == paper.id)
        ).scalars().all()
        for stale_link in existing_links:
            if stale_link.author_id not in desired_ids:
                session.delete(stale_link)
                changed = True

    for author, position in desired:
        current_link = session.execute(
            select(PaperAuthor).where(
                PaperAuthor.paper_id == paper.id, PaperAuthor.author_id == author.id
            )
        ).scalars().first()
        if current_link is None:
            session.add(
                PaperAuthor(paper_id=paper.id, author_id=author.id, author_position=position)
            )
            changed = True
        elif current_link.author_position != position:
            current_link.author_position = position
            changed = True

    return changed


def _reconcile_topics(
    session: Session, paper: Paper, topics: list[NormalizedTopic], replace: bool
) -> bool:
    changed = False
    desired_keys = {(t.topic, t.source) for t in topics}

    if replace:
        existing = session.execute(
            select(PaperTopic).where(PaperTopic.paper_id == paper.id)
        ).scalars().all()
        for stale_topic in existing:
            if (stale_topic.topic, stale_topic.source) not in desired_keys:
                session.delete(stale_topic)
                changed = True

    for t in topics:
        current_topic = session.execute(
            select(PaperTopic).where(
                PaperTopic.paper_id == paper.id,
                PaperTopic.topic == t.topic,
                PaperTopic.source == t.source,
            )
        ).scalars().first()
        if current_topic is None:
            session.add(PaperTopic(paper_id=paper.id, topic=t.topic, source=t.source, score=t.score))
            changed = True
        elif current_topic.score != t.score:
            current_topic.score = t.score
            changed = True

    return changed


def _resolve_paper_by_openalex_native_id(session: Session, openalex_native_id: str) -> Paper | None:
    """Resolves an OpenAlex work id to its canonical Paper via `paper_sources`
    rather than only `Paper.openalex_id`. `Paper.openalex_id`
    is a single add-only scalar that only ever holds the FIRST OpenAlex id a
    paper was created/matched with; a paper merged from multiple OpenAlex
    native ids via strong-identifier match (see `test_strong_identifier_match_merges_across_records`)
    has several *other* valid ids recorded only in `paper_sources`, which a
    lookup against the scalar column alone would miss."""
    paper_source = session.execute(
        select(PaperSource).where(
            PaperSource.source == "openalex", PaperSource.source_native_id == openalex_native_id
        )
    ).scalars().first()
    if paper_source is None:
        return None
    return session.get(Paper, paper_source.paper_id)


def _reconcile_citations(
    session: Session, paper: Paper, referenced_ids: list[str], replace: bool
) -> bool:
    """Persist citation edges and resolve targets already present in the corpus."""
    changed = False
    desired_ids = set(referenced_ids)

    if replace:
        existing = session.execute(
            select(Citation).where(Citation.citing_paper_id == paper.id)
        ).scalars().all()
        for stale_citation in existing:
            if stale_citation.cited_openalex_id not in desired_ids:
                session.delete(stale_citation)
                changed = True

    for cited_openalex_id in referenced_ids:
        current_citation = session.execute(
            select(Citation).where(
                Citation.citing_paper_id == paper.id,
                Citation.cited_openalex_id == cited_openalex_id,
            )
        ).scalars().first()
        if current_citation is not None:
            continue
        cited_paper = _resolve_paper_by_openalex_native_id(session, cited_openalex_id)
        session.add(
            Citation(
                citing_paper_id=paper.id,
                cited_openalex_id=cited_openalex_id,
                cited_paper_id=cited_paper.id if cited_paper is not None else None,
            )
        )
        changed = True

    return changed


def backfill_citations_for_newly_resolved_paper(session: Session, paper: Paper) -> int:
    """When a paper is ingested/updated, any previously-unresolved citation
    edges pointing at ANY of its OpenAlex native ids can now be resolved.
    This is a targeted backfill rather than a full rescan. It checks every
    `paper_sources` native id, not just `Paper.openalex_id`; see
    `_resolve_paper_by_openalex_native_id` for why the
    single scalar column is insufficient for a merged paper). Returns the
    number of edges resolved."""
    native_ids = session.execute(
        select(PaperSource.source_native_id).where(
            PaperSource.paper_id == paper.id, PaperSource.source == "openalex"
        )
    ).scalars().all()
    if not native_ids:
        return 0
    pending = session.execute(
        select(Citation).where(
            Citation.cited_openalex_id.in_(native_ids),
            Citation.cited_paper_id.is_(None),
        )
    ).scalars().all()
    for citation in pending:
        citation.cited_paper_id = paper.id
    return len(pending)


def upsert_canonical_paper(
    session: Session,
    adapters: AdapterRegistry,
    source: str,
    source_native_id: str,
    latest_record_id: int,
    source_url: str | None,
    normalized: NormalizedPaper,
) -> Paper:
    """Create or update the canonical Paper for this normalized record, plus
    its authors, topics, citations, and paper_sources link. Does not commit —
    caller controls the transaction boundary. `adapters` is the full
    AdapterRegistry, not just the current call's
    adapter — needed so cross-source reconciliation can use the right
    adapter for each OTHER source's payload shape.
    """
    existing_source_link = session.execute(
        select(PaperSource).where(
            PaperSource.source == source, PaperSource.source_native_id == source_native_id
        )
    ).scalars().first()

    # `replace=True` only for a same-source revision — see module docstring.
    replace = existing_source_link is not None
    scalar_changed = False
    other_authors: list[NormalizedAuthor] = []
    other_topics: list[NormalizedTopic] = []
    other_referenced_ids: list[str] = []

    if existing_source_link is not None:
        paper = session.get(Paper, existing_source_link.paper_id)
        assert paper is not None
        scalar_changed = _reconcile_identifiers_and_mutable_fields(session, paper, normalized)
        existing_source_link.latest_record_id = latest_record_id
        existing_source_link.source_url = source_url or existing_source_link.source_url

        other_authors, other_topics, other_referenced_ids = _gather_cross_source_state(
            session, adapters, paper.id, source, source_native_id
        )
    else:
        candidates = find_strong_identifier_matches(session, normalized)
        if len(candidates) > 1:
            # Conflicting strong identifiers: DOI and arXiv id point to
            # different existing papers. Do NOT silently merge onto either —
            # and do NOT set the disputed doi/arxiv_id on the new paper
            # either, since papers.doi and papers.arxiv_id have partial
            # unique indexes and one of the existing papers already owns
            # each value. The disputed identifiers are preserved as evidence
            # on the recorded conflict instead, and
            # that recorded conflict is what _identifier_is_disputed()
            # consults on every later revision so the suppression persists.
            paper = Paper(
                title=normalized.title,
                abstract=normalized.abstract,
                publication_date=normalized.publication_date,
                venue=normalized.venue,
                doi=None,
                arxiv_id=None,
                openalex_id=normalized.openalex_id,
                cited_by_count=normalized.cited_by_count,
                ingestion_status=IngestionStatus.INGESTED.value,
            )
            session.add(paper)
            session.flush()
            record_identifier_conflict(
                session,
                paper,
                candidates,
                disputed_doi=normalized.doi,
                disputed_arxiv_id=normalized.arxiv_id,
            )
        elif len(candidates) == 1:
            paper = candidates[0]
            scalar_changed = _reconcile_identifiers_and_mutable_fields(session, paper, normalized)
        else:
            paper = Paper(
                title=normalized.title,
                abstract=normalized.abstract,
                publication_date=normalized.publication_date,
                venue=normalized.venue,
                doi=normalized.doi,
                arxiv_id=normalized.arxiv_id,
                openalex_id=normalized.openalex_id,
                cited_by_count=normalized.cited_by_count,
                ingestion_status=IngestionStatus.INGESTED.value,
            )
            session.add(paper)
            session.flush()

        session.add(
            PaperSource(
                paper_id=paper.id,
                source=source,
                source_native_id=source_native_id,
                source_url=source_url,
                latest_record_id=latest_record_id,
            )
        )

    # Deterministic precedence: the current revision's
    # own data goes LAST in each list. _reconcile_* processes a list in
    # order and, when the same identity/key appears more than once (e.g. the
    # same author or topic re-derived from another source's possibly-stale
    # stored payload), whatever is processed last wins. Putting `normalized`
    # last means the fresh incoming data always wins over a re-derived other
    # source's view, rather than depending on arbitrary SQL query order.
    authors_changed = _reconcile_authors(
        session, paper, other_authors + normalized.authors, replace=replace
    )
    topics_changed = _reconcile_topics(
        session, paper, other_topics + normalized.topics, replace=replace
    )
    citations_changed = _reconcile_citations(
        session, paper, other_referenced_ids + normalized.referenced_ids, replace=replace
    )

    if scalar_changed or authors_changed or topics_changed or citations_changed:
        paper.updated_at = _now()

    # Title and date are required for normalized status; otherwise the paper
    # stays `ingested` and is excluded from radar processing.
    if paper.title and paper.publication_date is not None:
        paper.ingestion_status = IngestionStatus.NORMALIZED.value

    backfill_citations_for_newly_resolved_paper(session, paper)

    return paper
