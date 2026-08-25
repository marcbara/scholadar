from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.models.paper import Author, Paper, PaperAuthor
from research_intel.models.radar import (
    Finding,
    IdeaSeed,
    IdeaSeedSource,
    PaperDigest,
    PaperProfileAssessment,
    ResearchProfile,
    ResearchProfileVersion,
)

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


def _load_authors(
    session: Session, authors_by_paper: dict[int, list[str]], paper_ids: set[int]
) -> None:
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


def render_brief(
    session: Session,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
    *,
    since: date | None = None,
) -> str:
    statement = (
        select(PaperProfileAssessment, PaperDigest, Paper)
        .join(PaperDigest, PaperDigest.id == PaperProfileAssessment.paper_digest_id)
        .join(Paper, Paper.id == PaperProfileAssessment.paper_id)
        .where(PaperProfileAssessment.profile_version_id == profile_version.id)
    )
    if since is not None:
        statement = statement.where(Paper.publication_date >= since)
    historical_rows = list(session.execute(statement).all())
    historical_rows.sort(key=lambda row: (row[0].generated_at, row[0].id), reverse=True)
    latest_by_paper: dict[int, tuple[PaperProfileAssessment, PaperDigest, Paper]] = {}
    for row in historical_rows:
        latest_by_paper.setdefault(row[0].paper_id, (row[0], row[1], row[2]))
    rows = list(latest_by_paper.values())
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
        f"Scope: papers since {since.isoformat()}" if since else "Scope: all assessed papers",
        "",
        "## Attention queue",
        "",
    ]
    actionable = [row for row in rows if row[0].recommended_action != "ignore"]
    if not actionable:
        lines.append("No papers currently require attention.")
        lines.append("")
    for assessment, digest, paper in actionable:
        paper_date = paper.publication_date.isoformat() if paper.publication_date else "date unknown"
        lines.extend(
            [
                f"### {paper.title}",
                "",
                f"- Authors: {_author_byline(authors_by_paper[paper.id])}",
                f"- Venue: {paper.venue or 'Not available'}",
                f"- Date: {paper_date}",
                f"- Relevance: **{assessment.relevance}**",
                f"- Recommended action: **{assessment.recommended_action}**",
                f"- Input scope: `{digest.input_scope}` ({digest.status})",
                "",
                f"What the authors propose: {digest.proposed_approach or 'Not recoverable from current input.'}",
                "",
                f"Why it matters here: {assessment.why_it_matters}",
                "",
                "Reusable elements:",
                "",
                *_bullets(assessment.usable_elements),
                "",
                "Idea hooks:",
                "",
                *_bullets(assessment.idea_hooks),
                "",
            ]
        )

    idea_statement = select(IdeaSeed).where(IdeaSeed.profile_version_id == profile_version.id)
    if since is not None:
        idea_statement = idea_statement.where(IdeaSeed.generated_at >= since)
    ideas = list(session.execute(idea_statement.order_by(IdeaSeed.generated_at.desc())).scalars())
    lines.extend(["## Idea seeds", ""])
    if not ideas:
        lines.extend(["No idea seed was generated for this scope.", ""])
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
                f"Main uncertainty: {idea.main_uncertainty}",
                "",
                "Sources:",
                "",
            ]
        )
        for source, finding, paper in source_rows:
            byline = _author_byline(authors_by_paper[paper.id])
            lines.append(f"- [{source.role}] {paper.title} — {byline}: {finding.statement}")
        lines.append("")

    ignored = sum(1 for assessment, _, _ in rows if assessment.recommended_action == "ignore")
    insufficient = session.execute(
        select(PaperDigest.id).where(PaperDigest.status == "insufficient_input")
    ).scalars().all()
    lines.extend(
        [
            "## Run summary",
            "",
            f"- Assessed papers: {len(rows)}",
            f"- Attention queue: {len(actionable)}",
            f"- Ignored for this profile: {ignored}",
            f"- Digests with insufficient input (all profiles): {len(insufficient)}",
            f"- Idea seeds: {len(ideas)}",
            "",
        ]
    )
    return "\n".join(lines)
