"""Dated delta report for `scholadar run` (BACKLOG.md P0 "Useful
output") — deliberately separate from `radar/brief.py`'s full historical
corpus view. Shows only what this run's `run_id` actually produced: a fresh
PaperDigest/PaperProfileAssessment row only appears with THIS run's run_id
when the paper is genuinely new or its input changed (digest_paper /
assess_paper reuse the existing row, unchanged run_id, otherwise) — so
filtering by run_id is exactly "new or materially changed since the previous
run" for free, no separate delta bookkeeping needed.
"""

from __future__ import annotations

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from research_intel.models.paper import Author, Paper, PaperAuthor
from research_intel.models.radar import (
    Finding,
    IdeaFeedback,
    IdeaSeed,
    IdeaSeedSource,
    PaperDigest,
    PaperFeedback,
    PaperProfileAssessment,
    ProfileReferencePaper,
    ResearchProfile,
    ResearchProfileVersion,
)
from research_intel.radar.bibliography import versioned_duplicate_paper_ids

_ACTION_ORDER = {"investigate_now": 0, "use": 1, "read": 2, "watch": 3, "ignore": 4}


def _bullets(values: list[str], empty: str = "None recorded.") -> list[str]:
    if not values:
        return [f"- {empty}"]
    return [f"- {value}" for value in values]


def _author_byline(names: list[str], limit: int = 5) -> str:
    if not names:
        return "Not available"
    visible = ", ".join(names[:limit])
    return f"{visible} et al." if len(names) > limit else visible


def _load_authors(session: Session, authors_by_paper: dict[int, list[str]], paper_ids: set[int]) -> None:
    missing_ids = paper_ids - authors_by_paper.keys()
    if not missing_ids:
        return
    for paper_id in missing_ids:
        authors_by_paper[paper_id] = []
    author_rows = session.execute(
        select(PaperAuthor.paper_id, Author.display_name)
        .join(Author, Author.id == PaperAuthor.author_id)
        .where(PaperAuthor.paper_id.in_(missing_ids))
        .order_by(PaperAuthor.paper_id, PaperAuthor.author_position.nulls_last(), Author.id)
    ).all()
    for paper_id, display_name in author_rows:
        authors_by_paper[paper_id].append(display_name)


def render_run_report(
    session: Session,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
    run_id: int,
    source_warnings: tuple[str, ...] = (),
    feedback_discovery_queries: int = 0,
) -> str:
    reference_paper_ids = set(
        session.execute(
            select(ProfileReferencePaper.paper_id).where(ProfileReferencePaper.profile_id == profile.id)
        ).scalars()
    )

    rows = list(
        session.execute(
            select(PaperProfileAssessment, PaperDigest, Paper)
            .join(PaperDigest, PaperDigest.id == PaperProfileAssessment.paper_digest_id)
            .join(Paper, Paper.id == PaperProfileAssessment.paper_id)
            .where(
                PaperProfileAssessment.profile_version_id == profile_version.id,
                PaperProfileAssessment.run_id == run_id,
                PaperProfileAssessment.relevance.in_(("direct", "adjacent")),
                PaperProfileAssessment.recommended_action != "ignore",
                ~exists().where(
                    PaperFeedback.profile_id == profile.id,
                    PaperFeedback.paper_id == Paper.id,
                ),
            )
        ).all()
    )
    rows = [row for row in rows if row[2].id not in reference_paper_ids]
    duplicate_ids = versioned_duplicate_paper_ids([row[2] for row in rows])
    rows = [row for row in rows if row[2].id not in duplicate_ids]
    rows.sort(
        key=lambda row: (
            _ACTION_ORDER.get(row[0].recommended_action, 9),
            -(row[2].publication_date.toordinal() if row[2].publication_date else 0),
            row[2].id,
        )
    )
    authors_by_paper: dict[int, list[str]] = {}
    _load_authors(session, authors_by_paper, {paper.id for _, _, paper in rows})

    lines = [
        f"# Research radar: {profile.name}",
        "",
        f"Profile: `{profile.slug}` version {profile_version.version}",
        f"Run: {run_id}",
        "",
        "## New or changed relevant work",
        "",
    ]
    if not rows:
        lines.append("No relevant new or changed papers were found since the previous run.")
        lines.append("")
    for assessment, digest, paper in rows:
        paper_date = paper.publication_date.isoformat() if paper.publication_date else "date unknown"
        lines.extend(
            [
                f"### {paper.title}",
                "",
                f"- Authors: {_author_byline(authors_by_paper[paper.id])}",
                f"- Venue: {paper.venue or 'Not available'}",
                f"- Date: {paper_date}",
                f"- URL: {_paper_url(paper)}",
                f"- Relevance: **{assessment.relevance}**",
                f"- Recommended action: **{assessment.recommended_action}**",
                "",
                f"What the authors propose: {digest.proposed_approach or 'Not recoverable from current input.'}",
                "",
                f"Why it matters here: {assessment.why_it_matters}",
                "",
                "Reusable elements:",
                "",
                *_bullets(assessment.usable_elements),
                "",
            ]
        )

    ideas = list(
        session.execute(
            select(IdeaSeed)
            .where(
                IdeaSeed.profile_version_id == profile_version.id,
                IdeaSeed.run_id == run_id,
                ~exists().where(
                    IdeaFeedback.profile_id == profile.id,
                    IdeaFeedback.idea_seed_id == IdeaSeed.id,
                ),
            )
            .order_by(IdeaSeed.generated_at.desc())
        ).scalars()
    )
    lines.extend(["## New idea seeds", ""])
    if not ideas:
        lines.extend(["No idea seed was generated for this run.", ""])
    for idea in ideas:
        source_rows = list(
            session.execute(
                select(IdeaSeedSource, Finding, Paper)
                .join(Finding, Finding.id == IdeaSeedSource.finding_id)
                .join(Paper, Paper.id == Finding.paper_id)
                .where(IdeaSeedSource.idea_seed_id == idea.id)
                .order_by(Paper.id, Finding.id)
            ).all()
        )
        _load_authors(session, authors_by_paper, {paper.id for _, _, paper in source_rows})
        lines.extend(
            [
                f"### {idea.title}",
                "",
                f"Research question: {idea.research_question}",
                "",
                f"Mechanism: {idea.mechanism}",
                "",
                f"Why it might work: {idea.why_it_might_work}",
                "",
                f"First test: {idea.first_test}",
                "",
                "Sources:",
                "",
            ]
        )
        for source, finding, paper in source_rows:
            byline = _author_byline(authors_by_paper[paper.id])
            lines.append(f"- [{source.role}] {paper.title} — {byline}: {finding.statement}")
        lines.append("")

    lines.extend(
        [
            "## Run summary",
            "",
            f"- New or changed relevant papers: {len(rows)}",
            f"- New idea seeds: {len(ideas)}",
        ]
    )
    if feedback_discovery_queries:
        lines.append(
            f"- Feedback-guided searches: {feedback_discovery_queries} "
            "(from earlier useful/worth-reading decisions)"
        )
    if source_warnings:
        lines.append(f"- Source warnings: {', '.join(source_warnings)} did not complete")
        lines.append(
            "- Completed-source results were retained; this report may have reduced coverage."
        )
    lines.append("")
    return "\n".join(lines)


def _paper_url(paper: Paper) -> str:
    if paper.doi:
        return f"https://doi.org/{paper.doi}"
    if paper.arxiv_id:
        return f"https://arxiv.org/abs/{paper.arxiv_id}"
    if paper.openalex_id:
        return f"https://openalex.org/{paper.openalex_id}"
    return "Not available"
