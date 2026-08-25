"""Deterministic document identity verification. No LLM call — a matching or
conflicting DOI/arXiv ID is decisive; otherwise a conservative normalized
title-token-overlap threshold decides, and anything short of that is
`needs_review`, never silently `verified`.

Reads only the first two physical pages — identity verification is a much
narrower task than full extraction (extract.py, step 4) and must not depend
on it; this module has its own minimal pypdf read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader

from research_intel.models.enums import DocumentIdentityStatus

# Conservative — a real title typically overlaps far above this once
# normalized. It is named so it can be tuned from observed acquisition data.
TITLE_TOKEN_OVERLAP_THRESHOLD = 0.8
MIN_TITLE_TOKENS_FOR_MATCH = 3

_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")
_ARXIV_RE = re.compile(r"arxiv\s*[:\s]\s*(\d{4}\.\d{4,5}(?:v\d+)?)", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class IdentityResult:
    status: str  # DocumentIdentityStatus value
    evidence: dict = field(default_factory=dict)


def _normalize_doi(doi: str) -> str:
    return doi.strip().lower().removeprefix("https://doi.org/").removeprefix("doi:")


def _normalize_arxiv_id(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id.strip().lower())


def _tokenize(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


def extract_first_two_pages_text(pdf_path: str | Path) -> str:
    reader = PdfReader(str(pdf_path))
    pages = reader.pages[:2]
    return "\n".join(page.extract_text() or "" for page in pages)


def _title_overlap_score(page_text: str, expected_title: str) -> tuple[float, int]:
    title_tokens = _tokenize(expected_title)
    if not title_tokens:
        return 0.0, 0
    page_tokens = _tokenize(page_text)
    matched = title_tokens & page_tokens
    return len(matched) / len(title_tokens), len(title_tokens)


def verify_identity(
    pdf_path: str | Path,
    *,
    expected_title: str,
    expected_doi: str | None = None,
    expected_arxiv_id: str | None = None,
) -> IdentityResult:
    page_text = extract_first_two_pages_text(pdf_path)

    if expected_doi:
        doi_match = _DOI_RE.search(page_text)
        if doi_match:
            found = _normalize_doi(doi_match.group(0))
            if found == _normalize_doi(expected_doi):
                return IdentityResult(
                    status=DocumentIdentityStatus.VERIFIED.value,
                    evidence={"matched_via": "doi", "found_doi": found},
                )
            return IdentityResult(
                status=DocumentIdentityStatus.REJECTED.value,
                evidence={
                    "reason": "conflicting_doi",
                    "found_doi": found,
                    "expected_doi": _normalize_doi(expected_doi),
                },
            )

    if expected_arxiv_id:
        arxiv_match = _ARXIV_RE.search(page_text)
        if arxiv_match:
            found = _normalize_arxiv_id(arxiv_match.group(1))
            if found == _normalize_arxiv_id(expected_arxiv_id):
                return IdentityResult(
                    status=DocumentIdentityStatus.VERIFIED.value,
                    evidence={"matched_via": "arxiv_id", "found_arxiv_id": found},
                )
            return IdentityResult(
                status=DocumentIdentityStatus.REJECTED.value,
                evidence={
                    "reason": "conflicting_arxiv_id",
                    "found_arxiv_id": found,
                    "expected_arxiv_id": _normalize_arxiv_id(expected_arxiv_id),
                },
            )

    score, title_token_count = _title_overlap_score(page_text, expected_title)
    if title_token_count >= MIN_TITLE_TOKENS_FOR_MATCH and score >= TITLE_TOKEN_OVERLAP_THRESHOLD:
        return IdentityResult(
            status=DocumentIdentityStatus.VERIFIED.value,
            evidence={"matched_via": "title", "title_token_overlap": score, "title_tokens": title_token_count},
        )

    return IdentityResult(
        status=DocumentIdentityStatus.NEEDS_REVIEW.value,
        evidence={
            "reason": "no_strong_identity_signal",
            "title_token_overlap": score,
            "title_tokens": title_token_count,
        },
    )
