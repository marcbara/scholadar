"""Profile-scoped human feedback and the pending-review queue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from research_intel.models.enums import IdeaFeedbackStatus, PaperFeedbackStatus
from research_intel.models.paper import Author, Paper, PaperAuthor
from research_intel.models.radar import (
    IdeaFeedback,
    IdeaSeed,
    PaperFeedback,
    PaperProfileAssessment,
    ProfileReferencePaper,
    ResearchProfile,
    ResearchProfileVersion,
)
from research_intel.radar.bibliography import versioned_duplicate_paper_ids

_RELEVANCE_ORDER = {"direct": 0, "adjacent": 1}
_ACTION_ORDER = {"investigate_now": 0, "use": 1, "read": 2, "watch": 3}


@dataclass(frozen=True)
class PendingPaper:
    paper: Paper
    assessment: PaperProfileAssessment
    authors: tuple[str, ...]


def pending_papers(
    session: Session,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
) -> list[PendingPaper]:
    rows = list(
        session.execute(
            select(PaperProfileAssessment, Paper)
            .join(Paper, Paper.id == PaperProfileAssessment.paper_id)
            .where(
                PaperProfileAssessment.profile_version_id == profile_version.id,
                PaperProfileAssessment.relevance.in_(("direct", "adjacent")),
                PaperProfileAssessment.recommended_action != "ignore",
                ~exists().where(
                    PaperFeedback.profile_id == profile.id,
                    PaperFeedback.paper_id == Paper.id,
                ),
                ~exists().where(
                    ProfileReferencePaper.profile_id == profile.id,
                    ProfileReferencePaper.paper_id == Paper.id,
                ),
            )
            .order_by(PaperProfileAssessment.generated_at.desc(), PaperProfileAssessment.id.desc())
        ).all()
    )

    latest_by_paper: dict[int, tuple[PaperProfileAssessment, Paper]] = {}
    for assessment, paper in rows:
        latest_by_paper.setdefault(paper.id, (assessment, paper))
    latest_rows = list(latest_by_paper.values())
    duplicate_ids = versioned_duplicate_paper_ids([paper for _, paper in latest_rows])

    authors_by_paper: dict[int, list[str]] = {
        paper.id: [] for _, paper in latest_rows if paper.id not in duplicate_ids
    }
    if authors_by_paper:
        author_rows = session.execute(
            select(PaperAuthor.paper_id, Author.display_name)
            .join(Author, Author.id == PaperAuthor.author_id)
            .where(PaperAuthor.paper_id.in_(authors_by_paper))
            .order_by(PaperAuthor.paper_id, PaperAuthor.author_position.nulls_last(), Author.id)
        ).all()
        for paper_id, display_name in author_rows:
            authors_by_paper[paper_id].append(display_name)

    result = [
        PendingPaper(paper, assessment, tuple(authors_by_paper[paper.id]))
        for assessment, paper in latest_rows
        if paper.id not in duplicate_ids
    ]
    result.sort(
        key=lambda item: (
            _ACTION_ORDER.get(item.assessment.recommended_action, 9),
            _RELEVANCE_ORDER.get(item.assessment.relevance, 9),
            -(item.paper.publication_date.toordinal() if item.paper.publication_date else 0),
            item.paper.id,
        )
    )
    return result


def pending_ideas(
    session: Session,
    profile: ResearchProfile,
    profile_version: ResearchProfileVersion,
) -> list[IdeaSeed]:
    return list(
        session.execute(
            select(IdeaSeed)
            .where(
                IdeaSeed.profile_version_id == profile_version.id,
                ~exists().where(
                    IdeaFeedback.profile_id == profile.id,
                    IdeaFeedback.idea_seed_id == IdeaSeed.id,
                ),
            )
            .order_by(IdeaSeed.generated_at.desc(), IdeaSeed.id.desc())
        ).scalars()
    )


def set_paper_feedback(
    session: Session,
    profile_id: int,
    paper_id: int,
    status: PaperFeedbackStatus,
) -> PaperFeedback:
    row = session.get(PaperFeedback, (profile_id, paper_id))
    if row is None:
        row = PaperFeedback(profile_id=profile_id, paper_id=paper_id, status=status.value)
        session.add(row)
    else:
        row.status = status.value
        row.updated_at = datetime.now(UTC)
    return row


def set_idea_feedback(
    session: Session,
    profile: ResearchProfile,
    idea_seed_id: int,
    status: IdeaFeedbackStatus,
) -> IdeaFeedback:
    belongs_to_profile = session.execute(
        select(IdeaSeed.id)
        .join(ResearchProfileVersion, ResearchProfileVersion.id == IdeaSeed.profile_version_id)
        .where(
            IdeaSeed.id == idea_seed_id,
            ResearchProfileVersion.profile_id == profile.id,
        )
    ).scalar_one_or_none()
    if belongs_to_profile is None:
        raise ValueError(f"idea seed {idea_seed_id} does not belong to profile {profile.slug}")

    row = session.get(IdeaFeedback, (profile.id, idea_seed_id))
    if row is None:
        row = IdeaFeedback(
            profile_id=profile.id,
            idea_seed_id=idea_seed_id,
            status=status.value,
        )
        session.add(row)
    else:
        row.status = status.value
        row.updated_at = datetime.now(UTC)
    return row
