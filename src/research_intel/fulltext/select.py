"""Deterministic preferred-document selection: verified+extracted documents only, ordered by the configured
`preferred_version_order`, newest retrieval as the final tie-breaker. Never
merges text from different document versions."""

from __future__ import annotations

from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session

from research_intel.config import FullTextConfig
from research_intel.models.enums import DocumentIdentityStatus, TextExtractionStatus
from research_intel.models.fulltext import PaperDocument


def select_preferred_document(
    session: Session,
    paper_id: int,
    config: FullTextConfig,
    *,
    document_id_override: int | None = None,
) -> PaperDocument | None:
    if document_id_override is not None:
        document = session.get(PaperDocument, document_id_override)
        if document is None or document.paper_id != paper_id:
            raise ValueError(
                f"--document-id {document_id_override} does not reference a document for paper {paper_id}"
            )
        return document

    eligible = session.execute(
        sa_select(PaperDocument).where(
            PaperDocument.paper_id == paper_id,
            PaperDocument.identity_status == DocumentIdentityStatus.VERIFIED.value,
            PaperDocument.extraction_status == TextExtractionStatus.EXTRACTED.value,
        )
    ).scalars().all()
    if not eligible:
        return None

    order_index = {version: i for i, version in enumerate(config.preferred_version_order)}
    fallback_index = len(order_index)

    def _sort_key(document: PaperDocument) -> tuple[int, float]:
        return (order_index.get(document.version_kind, fallback_index), -document.retrieved_at.timestamp())

    return min(eligible, key=_sort_key)
