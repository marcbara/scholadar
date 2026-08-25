"""Page-preserving PDF text extraction for optional enrichment.
One lightweight parser (pypdf) — no OCR, no
multi-parser fallback, no chunking/RAG. A document that doesn't meet the
configured quality floors fails closed (`insufficient_text`); a document
whose assembled model input exceeds `max_analysis_characters` fails closed
(`document_too_large`) rather than being silently truncated.
"""

from __future__ import annotations

import hashlib
import re
import statistics
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pypdf import PdfReader
from sqlalchemy.orm import Session

from research_intel.config import FullTextConfig
from research_intel.models.enums import DocumentIdentityStatus, TextExtractionStatus
from research_intel.models.fulltext import PaperDocument, PaperDocumentPage
from research_intel.models.paper import Paper

EXTRACTION_VERSION = "pypdf-v1"

# Small, conservative controlled vocabulary — a heading is only detected
# when a short line normalizes to exactly one of these, never a generic
# "looks bold/short" heuristic that could hallucinate structure.
_HEADING_KEYWORDS = {
    "abstract",
    "introduction",
    "related work",
    "background",
    "preliminaries",
    "method",
    "methods",
    "methodology",
    "approach",
    "problem statement",
    "results",
    "experiments",
    "experimental results",
    "evaluation",
    "discussion",
    "limitations",
    "conclusion",
    "conclusions",
    "future work",
    "references",
    "acknowledgments",
    "acknowledgements",
    "appendix",
}
_HEADING_MAX_LEN = 60
_REPEATED_HSPACE_RE = re.compile(r"[ \t]+")
_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")
_LEADING_NUMBERING_RE = re.compile(r"^\d+(\.\d+)*\.?\s*")
# "Cc" = Unicode control-character category. Preserve everything else,
# including accented letters, math symbols, and other non-ASCII content
# genuinely present in scientific text — this is NOT an ASCII filter.
_KEEP_CONTROL_CHARS = {"\n", "\t"}


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    text: str
    detected_headings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ExtractionResult:
    pages: list[ExtractedPage]
    text_sha256: str
    quality_metrics: dict[str, int | float | str]


def _strip_control_characters(text: str) -> str:
    return "".join(ch for ch in text if ch in _KEEP_CONTROL_CHARS or unicodedata.category(ch) != "Cc")


def _normalize_page_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = _strip_control_characters(text)
    text = _REPEATED_HSPACE_RE.sub(" ", text)
    text = _EXCESS_BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


def _detect_headings(text: str) -> list[str]:
    headings = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or len(stripped) > _HEADING_MAX_LEN:
            continue
        normalized = _LEADING_NUMBERING_RE.sub("", stripped).strip().lower()
        if normalized in _HEADING_KEYWORDS:
            headings.append(stripped)
    return headings


def extract_document(pdf_path: str | Path) -> ExtractionResult:
    reader = PdfReader(str(pdf_path))
    pages: list[ExtractedPage] = []
    for page_number, page in enumerate(reader.pages, start=1):
        raw_text = page.extract_text() or ""
        normalized = _normalize_page_text(raw_text)
        pages.append(
            ExtractedPage(page_number=page_number, text=normalized, detected_headings=_detect_headings(normalized))
        )

    full_text = "\n".join(p.text for p in pages)
    text_sha256 = hashlib.sha256(full_text.encode("utf-8")).hexdigest()

    char_counts = [len(p.text) for p in pages]
    total_chars = sum(char_counts)
    nonempty_pages = sum(1 for c in char_counts if c > 0)
    page_count = len(pages)
    nonempty_fraction = (nonempty_pages / page_count) if page_count else 0.0

    quality_metrics: dict[str, int | float | str] = {
        "page_count": page_count,
        "total_characters": total_chars,
        "nonempty_page_count": nonempty_pages,
        "nonempty_page_fraction": round(nonempty_fraction, 4),
        "max_characters_per_page": max(char_counts) if char_counts else 0,
        "median_characters_per_page": statistics.median(char_counts) if char_counts else 0,
        "extraction_version": EXTRACTION_VERSION,
    }
    return ExtractionResult(pages=pages, text_sha256=text_sha256, quality_metrics=quality_metrics)


def build_model_input(pages: list[ExtractedPage]) -> str:
    """`[[PDF_PAGE n]]`-marked assembly — every page included, in
    order, never truncated. Callers must check the result's length against
    `max_analysis_characters` themselves and fail closed rather than slice
    this string."""
    parts = [f"[[PDF_PAGE {p.page_number}]]\n{p.text}" for p in pages]
    return "\n\n".join(parts)


def evaluate_extraction_status(result: ExtractionResult, model_input: str, config: FullTextConfig) -> str:
    if len(model_input) > config.max_analysis_characters:
        return TextExtractionStatus.DOCUMENT_TOO_LARGE.value
    total_chars = int(result.quality_metrics["total_characters"])
    nonempty_fraction = float(result.quality_metrics["nonempty_page_fraction"])
    if (
        total_chars < config.min_total_extracted_characters
        or nonempty_fraction < config.min_nonempty_page_fraction
    ):
        return TextExtractionStatus.INSUFFICIENT_TEXT.value
    return TextExtractionStatus.EXTRACTED.value


def run_extraction(session: Session, document: PaperDocument, config: FullTextConfig) -> None:
    """Extracts `document.local_path`, evaluates the quality gate, and
    persists status/metrics/page rows onto `document` and
    `paper_document_pages`. Does not commit — caller controls the
    transaction. Pages are persisted whenever extraction itself succeeds
    (even if the quality gate then fails the document) — never on a hard
    parser exception, where there is nothing genuine to persist."""
    try:
        result = extract_document(document.local_path)
    except Exception as exc:  # noqa: BLE001 — any parser failure must be audited, not crash the run
        document.extraction_status = TextExtractionStatus.FAILED.value
        document.extraction_error = f"{type(exc).__name__}: {exc}"
        document.updated_at = datetime.now(UTC)
        return

    model_input = build_model_input(result.pages)
    status = evaluate_extraction_status(result, model_input, config)

    document.extraction_status = status
    document.extraction_error = None
    document.extraction_version = EXTRACTION_VERSION
    document.page_count = result.quality_metrics["page_count"]  # type: ignore[assignment]
    document.extracted_text_sha256 = result.text_sha256
    document.extracted_char_count = result.quality_metrics["total_characters"]  # type: ignore[assignment]
    document.extraction_quality = result.quality_metrics
    document.updated_at = datetime.now(UTC)
    if (
        status == TextExtractionStatus.EXTRACTED.value
        and document.identity_status == DocumentIdentityStatus.VERIFIED.value
    ):
        paper = session.get(Paper, document.paper_id)
        if paper is not None:
            paper.full_text_available = True

    for page in result.pages:
        existing = session.get(PaperDocumentPage, (document.id, page.page_number))
        if existing is not None:
            continue
        session.add(
            PaperDocumentPage(
                paper_document_id=document.id,
                page_number=page.page_number,
                text=page.text,
                text_sha256=hashlib.sha256(page.text.encode("utf-8")).hexdigest(),
                char_count=len(page.text),
                detected_headings=page.detected_headings,
            )
        )
