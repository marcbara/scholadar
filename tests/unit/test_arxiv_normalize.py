"""normalize() is pure (no I/O) — testable against a recorded Atom-XML
fixture without network access, mirroring test_openalex_normalize.py."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from research_intel.sources.arxiv import ArxivAdapter, _hash_payload, _parse_feed
from research_intel.sources.base import RawRecord

FIXTURE_PATH = Path(__file__).parent.parent / "fixtures" / "arxiv_sample.xml"


@pytest.fixture
def entries() -> list[dict]:
    xml_text = FIXTURE_PATH.read_text(encoding="utf-8")
    parsed_entries, _total = _parse_feed(xml_text)
    return parsed_entries


@pytest.fixture
def adapter() -> ArxivAdapter:
    return ArxivAdapter()


def _raw_record(entry: dict) -> RawRecord:
    return RawRecord(
        source="arxiv",
        source_native_id=entry["id"].rsplit("/", 1)[-1].split("v")[0],
        retrieved_at=datetime.now(UTC),
        payload=entry,
        metadata_hash=_hash_payload(entry),
    )


def test_parse_feed_reads_total_results(entries: list[dict]) -> None:
    assert len(entries) == 2


def test_normalize_full_entry(adapter: ArxivAdapter, entries: list[dict]) -> None:
    normalized = adapter.normalize(_raw_record(entries[0]))

    assert normalized.title == "Adaptive Large Neighborhood Search for a Robust Scheduling Problem"
    assert normalized.abstract == "We propose an adaptive method for robust scheduling under uncertainty."
    assert normalized.publication_date == date(2025, 1, 1)
    assert normalized.doi == "10.1000/example.preprint"
    assert normalized.arxiv_id == "2501.01234"  # version suffix stripped
    assert normalized.openalex_id is None
    assert normalized.venue is None
    assert normalized.referenced_ids == []
    assert normalized.cited_by_count is None
    assert [a.display_name for a in normalized.authors] == ["Jane Researcher", "John Coauthor"]
    assert {t.topic for t in normalized.topics} == {"math.OC", "cs.DS"}
    assert all(t.source == "arxiv" for t in normalized.topics)


def test_normalize_entry_without_doi(adapter: ArxivAdapter, entries: list[dict]) -> None:
    normalized = adapter.normalize(_raw_record(entries[1]))
    assert normalized.doi == "10.48550/arxiv.2502.05678"
    assert normalized.title == "A Preprint With No DOI"
    assert normalized.arxiv_id == "2502.05678"


def test_extract_arxiv_id_strips_version_suffix() -> None:
    from research_intel.sources.arxiv import _extract_arxiv_id

    assert _extract_arxiv_id("http://arxiv.org/abs/2501.01234v2") == "2501.01234"
    assert _extract_arxiv_id("http://arxiv.org/abs/2501.01234") == "2501.01234"


def test_hash_payload_is_stable(entries: list[dict]) -> None:
    assert _hash_payload(entries[0]) == _hash_payload(entries[0])


def test_hash_payload_changes_with_content(entries: list[dict]) -> None:
    modified = dict(entries[0])
    modified["title"] = "A different title"
    assert _hash_payload(entries[0]) != _hash_payload(modified)
