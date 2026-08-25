"""Deterministic, profile-scoped discovery signals derived from human feedback.

The profile YAML remains the source of truth for the research line.  These
signals are disposable projections of explicit paper decisions: they are
recomputed for every run, never written back to the profile, and never remove
papers from consideration.  Positive feedback expands discovery; positive and
negative feedback only change candidate ordering.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.models.paper import Author, Paper, PaperAuthor, PaperTopic
from research_intel.models.radar import PaperFeedback
from research_intel.sources.base import SourceQuery

_POSITIVE_WEIGHTS = {"useful": 3, "worth_reading": 2}
_NEGATIVE_WEIGHTS = {"irrelevant": 3}


@dataclass(frozen=True)
class WatchedAuthor:
    display_name: str
    openalex_id: str | None
    score: int


@dataclass(frozen=True)
class FeedbackDiscoverySignals:
    watched_authors: tuple[WatchedAuthor, ...] = ()
    topic_scores: tuple[tuple[str, int], ...] = ()
    venue_scores: tuple[tuple[str, int], ...] = ()

    @property
    def learned_topics(self) -> tuple[str, ...]:
        return tuple(topic for topic, score in self.topic_scores if score > 0)


def _author_key(openalex_id: str | None, display_name: str) -> str:
    return f"openalex:{openalex_id.casefold()}" if openalex_id else f"name:{display_name.casefold()}"


def load_feedback_discovery_signals(
    session: Session, profile_id: int
) -> FeedbackDiscoverySignals:
    """Build explainable discovery signals from this profile's paper feedback."""
    feedback_rows = session.execute(
        select(PaperFeedback.paper_id, PaperFeedback.status).where(
            PaperFeedback.profile_id == profile_id
        )
    ).all()
    if not feedback_rows:
        return FeedbackDiscoverySignals()

    status_by_paper = {paper_id: status for paper_id, status in feedback_rows}
    paper_ids = set(status_by_paper)

    author_scores: dict[str, int] = defaultdict(int)
    authors: dict[str, tuple[str, str | None]] = {}
    author_positions: dict[str, int] = {}
    for paper_id, display_name, openalex_id, author_position in session.execute(
        select(
            PaperAuthor.paper_id,
            Author.display_name,
            Author.openalex_id,
            PaperAuthor.author_position,
        )
        .join(Author, Author.id == PaperAuthor.author_id)
        .where(PaperAuthor.paper_id.in_(paper_ids))
    ).all():
        key = _author_key(openalex_id, display_name)
        authors[key] = (display_name, openalex_id)
        position = author_position if author_position is not None else 999
        author_positions[key] = min(author_positions.get(key, 999), position)
        status = status_by_paper[paper_id]
        author_scores[key] += _POSITIVE_WEIGHTS.get(status, 0)
        author_scores[key] -= _NEGATIVE_WEIGHTS.get(status, 0)

    topic_display: dict[str, str] = {}
    topic_scores: dict[str, int] = defaultdict(int)
    seen_paper_topics: set[tuple[int, str]] = set()
    for paper_id, topic in session.execute(
        select(PaperTopic.paper_id, PaperTopic.topic).where(PaperTopic.paper_id.in_(paper_ids))
    ).all():
        key = topic.casefold()
        if (paper_id, key) in seen_paper_topics:
            continue
        seen_paper_topics.add((paper_id, key))
        topic_display.setdefault(key, topic)
        status = status_by_paper[paper_id]
        topic_scores[key] += _POSITIVE_WEIGHTS.get(status, 0)
        topic_scores[key] -= _NEGATIVE_WEIGHTS.get(status, 0)

    venue_display: dict[str, str] = {}
    venue_scores: dict[str, int] = defaultdict(int)
    for paper_id, venue in session.execute(
        select(Paper.id, Paper.venue).where(Paper.id.in_(paper_ids), Paper.venue.is_not(None))
    ).all():
        assert venue is not None
        key = venue.casefold()
        venue_display.setdefault(key, venue)
        status = status_by_paper[paper_id]
        venue_scores[key] += _POSITIVE_WEIGHTS.get(status, 0)
        venue_scores[key] -= _NEGATIVE_WEIGHTS.get(status, 0)

    watched_authors = tuple(
        WatchedAuthor(authors[key][0], authors[key][1], score)
        for key, score in sorted(
            author_scores.items(),
            key=lambda item: (
                -item[1],
                author_positions[item[0]],
                authors[item[0]][0].casefold(),
            ),
        )
        if score > 0
    )
    scored_topics = tuple(
        (topic_display[key], score)
        for key, score in sorted(
            topic_scores.items(), key=lambda item: (-item[1], topic_display[item[0]].casefold())
        )
        if score != 0
    )
    scored_venues = tuple(
        (venue_display[key], score)
        for key, score in sorted(
            venue_scores.items(), key=lambda item: (-item[1], venue_display[item[0]].casefold())
        )
        if score != 0
    )
    return FeedbackDiscoverySignals(watched_authors, scored_topics, scored_venues)


def plan_discovery_queries(
    terms: list[str],
    signals: FeedbackDiscoverySignals,
    since_date: date,
    max_profile_queries: int,
    max_feedback_queries: int,
    limit_per_source: int,
) -> list[SourceQuery]:
    """Plan bounded profile queries plus a few feedback-derived expansions."""
    unique_terms: list[str] = []
    seen_terms: set[str] = set()
    for raw_term in terms:
        term = raw_term.strip()
        key = term.casefold()
        if not term or key in seen_terms:
            continue
        seen_terms.add(key)
        unique_terms.append(term)

    if not unique_terms:
        raise ValueError("profile discovery requires at least one non-empty keyword or domain")

    profile_query_count = min(max_profile_queries, limit_per_source)
    queries = [
        SourceQuery(topics=[term], date_from=since_date, origin="profile")
        for term in unique_terms[:profile_query_count]
    ]

    feedback_queries: list[SourceQuery] = []
    for author in signals.watched_authors:
        feedback_queries.append(
            SourceQuery(
                author_name=author.display_name,
                author_openalex_id=author.openalex_id,
                date_from=since_date,
                origin="feedback",
            )
        )
    for topic in signals.learned_topics:
        if topic.casefold() not in seen_terms:
            feedback_queries.append(
                SourceQuery(topics=[topic], date_from=since_date, origin="feedback")
            )
    feedback_capacity = min(max_feedback_queries, limit_per_source - len(queries))
    queries.extend(feedback_queries[:feedback_capacity])

    query_count = len(queries)
    base_limit, extra = divmod(limit_per_source, query_count)
    return [
        SourceQuery(
            topics=query.topics,
            author_name=query.author_name,
            author_openalex_id=query.author_openalex_id,
            date_from=query.date_from,
            date_to=query.date_to,
            venue=query.venue,
            limit=base_limit + (1 if index < extra else 0),
            origin=query.origin,
        )
        for index, query in enumerate(queries)
    ]


def rank_candidate_ids(
    session: Session,
    candidate_ids: set[int],
    signals: FeedbackDiscoverySignals,
) -> list[int]:
    """Order candidates by feedback affinity; never filters a candidate out."""
    if not candidate_ids:
        return []

    author_scores = {
        _author_key(author.openalex_id, author.display_name): author.score
        for author in signals.watched_authors
    }
    topic_scores = {topic.casefold(): score for topic, score in signals.topic_scores}
    venue_scores = {venue.casefold(): score for venue, score in signals.venue_scores}
    scores = dict.fromkeys(candidate_ids, 0)

    for paper_id, display_name, openalex_id in session.execute(
        select(PaperAuthor.paper_id, Author.display_name, Author.openalex_id)
        .join(Author, Author.id == PaperAuthor.author_id)
        .where(PaperAuthor.paper_id.in_(candidate_ids))
    ).all():
        scores[paper_id] += 10 * author_scores.get(_author_key(openalex_id, display_name), 0)

    for paper_id, topic in session.execute(
        select(PaperTopic.paper_id, PaperTopic.topic).where(PaperTopic.paper_id.in_(candidate_ids))
    ).all():
        scores[paper_id] += 2 * topic_scores.get(topic.casefold(), 0)

    papers = session.execute(
        select(Paper.id, Paper.venue, Paper.publication_date).where(Paper.id.in_(candidate_ids))
    ).all()
    date_ordinals: dict[int, int] = {}
    for paper_id, venue, publication_date in papers:
        date_ordinals[paper_id] = publication_date.toordinal() if publication_date else 0
        if venue:
            scores[paper_id] += 3 * venue_scores.get(venue.casefold(), 0)

    return sorted(
        candidate_ids,
        key=lambda paper_id: (
            -scores[paper_id],
            -date_ordinals.get(paper_id, 0),
            paper_id,
        ),
    )
