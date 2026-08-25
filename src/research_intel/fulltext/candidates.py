"""Optional full-text PDF candidate discovery.
Pure query over already-stored source records — never re-fetches metadata,
never scrapes a DOI/publisher landing page, never guesses a manual import.
Ordering is fixed and significant: arXiv direct PDF first, then OpenAlex's
own best-OA location, then its other locations, then a last-resort OA URL
that MIGHT be a direct PDF (checked at fetch time, not here).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.models.enums import DocumentSourceKind, DocumentVersionKind
from research_intel.models.paper import PaperSource, SourceRecord

_OPENALEX_VERSION_MAP = {
    "publishedVersion": DocumentVersionKind.PUBLISHED.value,
    "acceptedVersion": DocumentVersionKind.ACCEPTED_MANUSCRIPT.value,
    "submittedVersion": DocumentVersionKind.PREPRINT.value,
}


@dataclass(frozen=True)
class DocumentCandidate:
    source_kind: str  # DocumentSourceKind value
    url: str
    version_kind: str  # DocumentVersionKind value


def _version_kind_from_location(location: dict) -> str:
    return _OPENALEX_VERSION_MAP.get(location.get("version", ""), DocumentVersionKind.UNKNOWN.value)


def discover_candidates(session: Session, paper_id: int) -> list[DocumentCandidate]:
    candidates: list[DocumentCandidate] = []
    seen_urls: set[str] = set()

    # 1. arXiv direct PDF, derived from a linked paper_sources row — never
    # from Paper.arxiv_id alone, so this only fires for a paper genuinely
    # ingested from arXiv (not merely cross-referenced via OpenAlex metadata).
    arxiv_link = session.execute(
        select(PaperSource).where(PaperSource.paper_id == paper_id, PaperSource.source == "arxiv")
    ).scalars().first()
    if arxiv_link is not None:
        url = f"https://arxiv.org/pdf/{arxiv_link.source_native_id}"
        candidates.append(
            DocumentCandidate(
                source_kind=DocumentSourceKind.ARXIV.value,
                url=url,
                version_kind=DocumentVersionKind.PREPRINT.value,
            )
        )
        seen_urls.add(url)

    # 2/3/4. OpenAlex — best_oa_location.pdf_url, then other locations'
    # pdf_url values (deduplicated), then a last-resort OA landing URL.
    openalex_link = session.execute(
        select(PaperSource).where(PaperSource.paper_id == paper_id, PaperSource.source == "openalex")
    ).scalars().first()
    if openalex_link is not None:
        record = session.get(SourceRecord, openalex_link.latest_record_id)
        if record is not None:
            work = record.raw_metadata
            best_location = work.get("best_oa_location") or {}
            best_pdf_url = best_location.get("pdf_url")
            if best_pdf_url and best_pdf_url not in seen_urls:
                candidates.append(
                    DocumentCandidate(
                        source_kind=DocumentSourceKind.OPENALEX_OA.value,
                        url=best_pdf_url,
                        version_kind=_version_kind_from_location(best_location),
                    )
                )
                seen_urls.add(best_pdf_url)

            for location in work.get("locations") or []:
                pdf_url = location.get("pdf_url")
                if pdf_url and pdf_url not in seen_urls:
                    candidates.append(
                        DocumentCandidate(
                            source_kind=DocumentSourceKind.OPENALEX_OA.value,
                            url=pdf_url,
                            version_kind=_version_kind_from_location(location),
                        )
                    )
                    seen_urls.add(pdf_url)

            # Last resort: the OA landing URL itself, only useful when it
            # turns out to BE a direct PDF response — fetch.py decides that
            # from the actual response, not from this URL's shape.
            oa_url = best_location.get("url")
            if oa_url and oa_url not in seen_urls:
                candidates.append(
                    DocumentCandidate(
                        source_kind=DocumentSourceKind.OPENALEX_OA.value,
                        url=oa_url,
                        version_kind=_version_kind_from_location(best_location),
                    )
                )
                seen_urls.add(oa_url)

    return candidates
