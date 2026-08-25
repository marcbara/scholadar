"""Pure OpenAlex normalization tests against recorded fixtures."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from research_intel.sources.base import RawRecord
from research_intel.sources.openalex import OpenAlexAdapter, _hash_payload

FIXTURE_PATH = Path(__file__).parent.parent / "fixtures" / "openalex_sample.json"


@pytest.fixture
def works() -> list[dict]:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return data["works"]


@pytest.fixture
def adapter() -> OpenAlexAdapter:
    return OpenAlexAdapter(mailto="test@example.com")


def _raw_record(work: dict) -> RawRecord:
    return RawRecord(
        source="openalex",
        source_native_id=work["id"].rsplit("/", 1)[-1],
        retrieved_at=datetime.now(UTC),
        payload=work,
        metadata_hash=_hash_payload(work),
    )


def test_normalize_full_record(adapter: OpenAlexAdapter, works: list[dict]) -> None:
    normalized = adapter.normalize(_raw_record(works[0]))

    assert normalized.title.startswith("Adaptive Large Neighborhood Search")
    assert normalized.doi == "10.1000/example.alns"
    assert normalized.openalex_id == "W4392000001"
    assert normalized.publication_date == date(2025, 3, 12)
    assert normalized.venue == "European Journal of Operational Research"
    assert normalized.cited_by_count == 4
    assert len(normalized.authors) == 2
    assert normalized.authors[0].display_name == "Jane Researcher"
    assert normalized.authors[0].position == 0
    assert {t.topic for t in normalized.topics} == {"Metaheuristics", "Vehicle Routing Problem"}
    assert normalized.referenced_ids == ["W2000000010", "W2000000011"]


def test_normalize_reconstructs_abstract_from_inverted_index(
    adapter: OpenAlexAdapter, works: list[dict]
) -> None:
    normalized = adapter.normalize(_raw_record(works[0]))
    assert normalized.abstract == "We propose an adaptive large neighborhood search method."


def test_normalize_handles_missing_date_and_abstract(
    adapter: OpenAlexAdapter, works: list[dict]
) -> None:
    normalized = adapter.normalize(_raw_record(works[1]))
    assert normalized.publication_date is None
    assert normalized.abstract is None
    assert normalized.doi is None
    assert normalized.arxiv_id == "2501.00002"
    assert normalized.venue is None
    assert normalized.authors == []


def test_normalize_handles_null_primary_source_and_derives_arxiv_id_from_doi(
    adapter: OpenAlexAdapter, works: list[dict]
) -> None:
    work = dict(works[0])
    work["doi"] = "https://doi.org/10.48550/arXiv.2401.02051"
    work["ids"] = {"openalex": work["id"]}
    work["primary_location"] = {"source": None, "raw_source_name": "Proceedings"}

    normalized = adapter.normalize(_raw_record(work))

    assert normalized.venue is None
    assert normalized.doi == "10.48550/arxiv.2401.02051"
    assert normalized.arxiv_id == "2401.02051"


def test_hash_payload_is_stable(works: list[dict]) -> None:
    assert _hash_payload(works[0]) == _hash_payload(works[0])


def test_hash_payload_changes_with_content(works: list[dict]) -> None:
    modified = dict(works[0])
    modified["cited_by_count"] = 999
    assert _hash_payload(works[0]) != _hash_payload(modified)
