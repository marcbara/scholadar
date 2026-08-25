"""Deduplication policy:

Automatic merge only on strong identifiers (DOI, arXiv id, validated
cross-source id mappings). Title+year fuzzy matches are recorded as
`duplicate_candidates` with evidence and a score — never auto-merged. The
system's preference for false negatives applies to entity resolution too.
"""

from __future__ import annotations

from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.models.paper import DuplicateCandidate, Paper
from research_intel.sources.base import NormalizedPaper

FUZZY_TITLE_THRESHOLD = 0.90


def find_strong_identifier_matches(session: Session, normalized: NormalizedPaper) -> list[Paper]:
    """Match by DOI and/or arXiv id. Excludes rows already marked duplicate.

    Returns every DISTINCT paper matched. The caller must check the length:
    exactly one match is a safe auto-merge; more than one means the supplied
    identifiers point to different existing papers and must not be silently
    resolved by picking the first match.
    """
    matches: dict[int, Paper] = {}
    if normalized.doi:
        match = session.execute(
            select(Paper).where(Paper.is_duplicate_of.is_(None), Paper.doi == normalized.doi)
        ).scalars().first()
        if match is not None:
            matches[match.id] = match
    if normalized.arxiv_id:
        match = session.execute(
            select(Paper).where(
                Paper.is_duplicate_of.is_(None), Paper.arxiv_id == normalized.arxiv_id
            )
        ).scalars().first()
        if match is not None:
            matches[match.id] = match
    return list(matches.values())


def record_identifier_conflict(
    session: Session,
    paper: Paper,
    conflicting: list[Paper],
    disputed_doi: str | None = None,
    disputed_arxiv_id: str | None = None,
) -> None:
    """Record that `paper`'s supplied identifiers matched multiple distinct
    existing papers. Called both for a new conflicting record and when a later
    revision reintroduces a disputed identifier. The operation is idempotent
    and never resolves a conflict silently; it is always surfaced as a
    duplicate_candidates entry for human review. The disputed identifiers
    are NOT set on `paper` itself (they'd collide with the partial unique
    indexes on papers.doi/arxiv_id since an existing paper already owns each
    value) — they are preserved here as evidence instead, keyed by
    `suppressed_on_paper_id` (the paper whose identifier is being held back,
    not necessarily a freshly-created one)."""
    for other in conflicting:
        if other.id == paper.id:
            continue
        paper_a_id, paper_b_id = sorted((paper.id, other.id))
        exists = session.execute(
            select(DuplicateCandidate).where(
                DuplicateCandidate.paper_a_id == paper_a_id,
                DuplicateCandidate.paper_b_id == paper_b_id,
                DuplicateCandidate.match_method == "conflicting_strong_identifiers",
            )
        ).scalars().first()
        if exists is not None:
            continue
        session.add(
            DuplicateCandidate(
                paper_a_id=paper_a_id,
                paper_b_id=paper_b_id,
                match_method="conflicting_strong_identifiers",
                score=1.0,
                evidence={
                    "reason": "DOI and arXiv id on the same incoming record matched "
                    "different existing papers; automatic merge was refused.",
                    "suppressed_on_paper_id": paper.id,
                    "disputed_doi": disputed_doi,
                    "disputed_arxiv_id": disputed_arxiv_id,
                },
                status="open",
            )
        )


def _normalize_title(title: str) -> str:
    return " ".join(title.lower().split())


def find_and_record_fuzzy_candidates(session: Session, paper: Paper) -> list[DuplicateCandidate]:
    """Compare `paper` against other papers with the same publication year.
    Any match above FUZZY_TITLE_THRESHOLD is recorded as an OPEN candidate —
    it is never merged automatically. Returns the newly created candidates.
    """
    if paper.publication_date is None:
        return []

    year = paper.publication_date.year
    candidates_stmt = select(Paper).where(
        Paper.id != paper.id,
        Paper.is_duplicate_of.is_(None),
    )
    others = session.execute(candidates_stmt).scalars().all()

    norm_title_a = _normalize_title(paper.title)
    created: list[DuplicateCandidate] = []

    for other in others:
        if other.publication_date is None or other.publication_date.year != year:
            continue
        norm_title_b = _normalize_title(other.title)
        score = SequenceMatcher(None, norm_title_a, norm_title_b).ratio()
        if score < FUZZY_TITLE_THRESHOLD:
            continue

        paper_a_id, paper_b_id = sorted((paper.id, other.id))
        existing = session.execute(
            select(DuplicateCandidate).where(
                DuplicateCandidate.paper_a_id == paper_a_id,
                DuplicateCandidate.paper_b_id == paper_b_id,
                DuplicateCandidate.match_method == "title_year_fuzzy",
            )
        ).scalars().first()
        if existing is not None:
            continue

        candidate = DuplicateCandidate(
            paper_a_id=paper_a_id,
            paper_b_id=paper_b_id,
            match_method="title_year_fuzzy",
            score=score,
            evidence={
                "title_a": paper.title,
                "title_b": other.title,
                "year": year,
                "similarity": score,
            },
            status="open",
        )
        session.add(candidate)
        created.append(candidate)

    return created
