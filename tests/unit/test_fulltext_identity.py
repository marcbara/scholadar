from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from pdf_builder import build_minimal_pdf  # noqa: E402

from research_intel.fulltext.identity import verify_identity
from research_intel.models.enums import DocumentIdentityStatus


def _pdf(tmp_path: Path, pages_text: list[str]) -> Path:
    path = tmp_path / "test.pdf"
    path.write_bytes(build_minimal_pdf(pages_text))
    return path


def test_matching_doi_verifies(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["Some Paper Title\nDOI: 10.1234/abcd.5678", "Body text."])
    result = verify_identity(path, expected_title="Some Paper Title", expected_doi="10.1234/abcd.5678")
    assert result.status == DocumentIdentityStatus.VERIFIED.value
    assert result.evidence["matched_via"] == "doi"


def test_conflicting_doi_rejects_even_with_similar_title(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["Some Paper Title\nDOI: 10.9999/wrong.0000"])
    result = verify_identity(path, expected_title="Some Paper Title", expected_doi="10.1234/abcd.5678")
    assert result.status == DocumentIdentityStatus.REJECTED.value
    assert result.evidence["reason"] == "conflicting_doi"


def test_matching_arxiv_id_verifies(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["A Paper\narXiv:2301.01234v2"])
    result = verify_identity(path, expected_title="A Paper", expected_arxiv_id="2301.01234")
    assert result.status == DocumentIdentityStatus.VERIFIED.value
    assert result.evidence["matched_via"] == "arxiv_id"


def test_conflicting_arxiv_id_rejects(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["A Paper\narXiv:1999.00001"])
    result = verify_identity(path, expected_title="A Paper", expected_arxiv_id="2301.01234")
    assert result.status == DocumentIdentityStatus.REJECTED.value
    assert result.evidence["reason"] == "conflicting_arxiv_id"


def test_high_title_overlap_verifies_without_doi_or_arxiv(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["Adaptive Large Neighborhood Search For Vehicle Routing\nAuthors: A. B."])
    result = verify_identity(path, expected_title="Adaptive Large Neighborhood Search For Vehicle Routing")
    assert result.status == DocumentIdentityStatus.VERIFIED.value
    assert result.evidence["matched_via"] == "title"


def test_low_title_overlap_needs_review(tmp_path: Path) -> None:
    path = _pdf(tmp_path, ["Completely Unrelated Document About Gardening"])
    result = verify_identity(path, expected_title="Adaptive Large Neighborhood Search For Vehicle Routing")
    assert result.status == DocumentIdentityStatus.NEEDS_REVIEW.value


def test_short_title_never_auto_verifies_on_trivial_overlap(tmp_path: Path) -> None:
    # A 1-2 word title could spuriously "fully overlap" with any document
    # mentioning those common words — MIN_TITLE_TOKENS_FOR_MATCH guards this.
    path = _pdf(tmp_path, ["This document discusses routing extensively."])
    result = verify_identity(path, expected_title="Routing")
    assert result.status == DocumentIdentityStatus.NEEDS_REVIEW.value
