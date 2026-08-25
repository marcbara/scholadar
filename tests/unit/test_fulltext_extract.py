from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from pdf_builder import build_corrupt_pdf, build_minimal_pdf  # noqa: E402

from research_intel.config import FullTextConfig
from research_intel.fulltext.extract import (
    EXTRACTION_VERSION,
    build_model_input,
    evaluate_extraction_status,
    extract_document,
)
from research_intel.models.enums import TextExtractionStatus


def _write_pdf(tmp_path: Path, pages_text: list[str]) -> Path:
    path = tmp_path / "test.pdf"
    path.write_bytes(build_minimal_pdf(pages_text))
    return path


def test_extract_document_preserves_page_order_and_text(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["Introduction\nWe study X.", "Results\nWe find Y."])
    result = extract_document(path)
    assert [p.page_number for p in result.pages] == [1, 2]
    assert "We study X." in result.pages[0].text
    assert "We find Y." in result.pages[1].text


def test_extract_document_stores_empty_pages_with_zero_char_count(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["Some content here.", ""])
    result = extract_document(path)
    assert len(result.pages) == 2
    assert result.pages[1].text == ""
    assert result.quality_metrics["nonempty_page_count"] == 1


def test_extract_document_hash_is_deterministic(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["Stable content."])
    r1 = extract_document(path)
    r2 = extract_document(path)
    assert r1.text_sha256 == r2.text_sha256


def test_extract_document_records_extraction_version(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["Content."])
    result = extract_document(path)
    assert result.quality_metrics["extraction_version"] == EXTRACTION_VERSION


def test_heading_detection_matches_known_vocabulary(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["Abstract\nWe present a method.\nLimitations\nOnly tested once."])
    result = extract_document(path)
    headings = result.pages[0].detected_headings
    assert "Abstract" in headings
    assert "Limitations" in headings


def test_heading_detection_ignores_long_lines() -> None:
    from research_intel.fulltext.extract import _detect_headings

    long_line = "results " * 20  # far longer than the heading length cap
    assert _detect_headings(long_line) == []


def test_normalize_page_text_preserves_unicode() -> None:
    from research_intel.fulltext.extract import _normalize_page_text

    text = "café résumé — naïve α β γ"
    assert _normalize_page_text(text) == text


def test_normalize_page_text_strips_control_characters_not_content() -> None:
    from research_intel.fulltext.extract import _normalize_page_text

    text = "hello\x00\x01world"
    assert _normalize_page_text(text) == "helloworld"


def test_normalize_page_text_collapses_repeated_whitespace() -> None:
    from research_intel.fulltext.extract import _normalize_page_text

    assert _normalize_page_text("a    b\t\tc") == "a b c"


def test_build_model_input_includes_page_markers_in_order(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["First", "Second"])
    result = extract_document(path)
    model_input = build_model_input(result.pages)
    assert model_input.index("[[PDF_PAGE 1]]") < model_input.index("[[PDF_PAGE 2]]")
    assert "First" in model_input
    assert "Second" in model_input


def test_build_model_input_never_truncates_middle_pages(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, [f"Page {i} content" for i in range(1, 6)])
    result = extract_document(path)
    model_input = build_model_input(result.pages)
    for i in range(1, 6):
        assert f"Page {i} content" in model_input


def _config(**overrides) -> FullTextConfig:
    defaults: dict = {}
    defaults.update(overrides)
    return FullTextConfig(**defaults)


def test_evaluate_status_extracted_for_normal_document(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["A" * 5000])
    result = extract_document(path)
    model_input = build_model_input(result.pages)
    status = evaluate_extraction_status(result, model_input, _config())
    assert status == TextExtractionStatus.EXTRACTED.value


def test_evaluate_status_insufficient_text_below_floor(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["short"])
    result = extract_document(path)
    model_input = build_model_input(result.pages)
    status = evaluate_extraction_status(result, model_input, _config(min_total_extracted_characters=10000))
    assert status == TextExtractionStatus.INSUFFICIENT_TEXT.value


def test_evaluate_status_insufficient_text_below_nonempty_fraction(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["A" * 5000, "", "", ""])
    result = extract_document(path)
    model_input = build_model_input(result.pages)
    status = evaluate_extraction_status(result, model_input, _config(min_nonempty_page_fraction=0.9))
    assert status == TextExtractionStatus.INSUFFICIENT_TEXT.value


def test_evaluate_status_document_too_large_fails_closed_not_truncated(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path, ["A" * 5000])
    result = extract_document(path)
    model_input = build_model_input(result.pages)
    status = evaluate_extraction_status(result, model_input, _config(max_analysis_characters=100))
    assert status == TextExtractionStatus.DOCUMENT_TOO_LARGE.value


def test_evaluate_status_document_too_large_takes_precedence_over_insufficient() -> None:
    # Degenerate but real case: tiny extracted content that STILL exceeds
    # an absurdly small max_analysis_characters — too_large must win, since
    # it's the harder architectural constraint (§7).
    from research_intel.fulltext.extract import ExtractionResult

    result = ExtractionResult(
        pages=[], text_sha256="x", quality_metrics={"total_characters": 5, "nonempty_page_fraction": 1.0}
    )
    status = evaluate_extraction_status(
        result, "x" * 50, _config(max_analysis_characters=10, min_total_extracted_characters=10000)
    )
    assert status == TextExtractionStatus.DOCUMENT_TOO_LARGE.value


def test_extract_document_raises_on_corrupt_pdf(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(build_corrupt_pdf())
    with pytest.raises(Exception):  # noqa: B017 — pypdf's own exception type, not our concern here
        extract_document(path)
