"""Conservative presentation-level handling of repository DOI versions.

Some repositories expose both a concept DOI and version DOI (for example
``10.x/item`` and ``10.x/item.v1``), which OpenAlex may return as separate
works. Canonical ingestion intentionally keeps those records explicit because
they carry different identifiers. Reports and idea mixing, however, should not
show/count the same titled work twice.
"""

from __future__ import annotations

import re

from research_intel.models.paper import Paper

_VERSION_SUFFIX = re.compile(r"\.v\d+$", re.IGNORECASE)


def versioned_duplicate_paper_ids(papers: list[Paper]) -> set[int]:
    """Return presentation duplicates only when DOI family and title agree.

    The unsuffixed concept DOI is preferred. No Paper or PaperSource row is
    merged or mutated; this is deliberately narrower than entity resolution.
    """
    groups: dict[tuple[str, str], list[Paper]] = {}
    for paper in papers:
        if paper.doi is None or _VERSION_SUFFIX.search(paper.doi) is None:
            continue
        family = _VERSION_SUFFIX.sub("", paper.doi)
        title = " ".join(paper.title.casefold().split())
        related = [
            candidate
            for candidate in papers
            if candidate.doi is not None
            and _VERSION_SUFFIX.sub("", candidate.doi) == family
            and " ".join(candidate.title.casefold().split()) == title
        ]
        if len(related) > 1:
            groups[(family, title)] = related

    duplicates: set[int] = set()
    for (family, _title), related in groups.items():
        preferred = min(related, key=lambda paper: (paper.doi != family, paper.id))
        duplicates.update(paper.id for paper in related if paper.id != preferred.id)
    return duplicates
