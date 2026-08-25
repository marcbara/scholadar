"""Live OpenAlex API contract test. Excluded from the default `pytest` run;
run explicitly with `pytest -m external` when you want
to verify the adapter still matches OpenAlex's actual API shape (e.g. this
is what would have caught the per_page/per-page parameter name drift).

Hits the real network. No API key required — OpenAlex is a free public API.
"""

from __future__ import annotations

import pytest

from research_intel.sources.base import SourceQuery
from research_intel.sources.openalex import OpenAlexAdapter

pytestmark = pytest.mark.external


async def test_search_returns_the_requested_number_of_records() -> None:
    adapter = OpenAlexAdapter(mailto="scholadar-contract-test@example.com")
    try:
        records = [
            r async for r in adapter.search(SourceQuery(topics=["combinatorial optimization"], limit=5))
        ]
    finally:
        await adapter.aclose()

    assert len(records) == 5
    for record in records:
        assert record.source == "openalex"
        assert record.source_native_id.startswith("W")
        assert "title" in record.payload or "display_name" in record.payload


async def test_per_page_parameter_is_accepted_and_honored() -> None:
    """Directly guards against the per-page vs per_page drift this review
    caught: request a small per_page and confirm the API actually returns
    that many results per page rather than silently defaulting."""
    adapter = OpenAlexAdapter(mailto="scholadar-contract-test@example.com")
    try:
        page = await adapter._get(
            {"search": "combinatorial optimization", "per_page": 3, "mailto": adapter._mailto, "cursor": "*"}
        )
    finally:
        await adapter.aclose()

    assert len(page["results"]) == 3


async def test_normalize_handles_a_real_work_record() -> None:
    adapter = OpenAlexAdapter(mailto="scholadar-contract-test@example.com")
    try:
        record = None
        async for r in adapter.search(SourceQuery(topics=["combinatorial optimization"], limit=1)):
            record = r
    finally:
        await adapter.aclose()

    assert record is not None
    normalized = adapter.normalize(record)
    assert normalized.title
    assert normalized.openalex_id == record.source_native_id
