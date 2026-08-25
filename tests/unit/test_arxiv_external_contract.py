"""Live arXiv API contract test guarding against upstream API drift.

Excluded from the default `pytest` run; run explicitly with
`pytest -m external`. Hits the real network. No API key required.
"""

from __future__ import annotations

import pytest

from research_intel.sources.arxiv import ArxivAdapter
from research_intel.sources.base import SourceQuery

pytestmark = pytest.mark.external


async def test_search_returns_the_requested_number_of_records() -> None:
    adapter = ArxivAdapter(min_request_interval=3.0)
    try:
        records = [r async for r in adapter.search(SourceQuery(topics=["combinatorial optimization"], limit=3))]
    finally:
        await adapter.aclose()

    assert len(records) == 3
    for record in records:
        assert record.source == "arxiv"
        assert "." in record.source_native_id  # arXiv ids look like 2501.01234
        assert "title" in record.payload


async def test_normalize_handles_a_real_entry() -> None:
    adapter = ArxivAdapter(min_request_interval=3.0)
    try:
        record = None
        async for r in adapter.search(SourceQuery(topics=["combinatorial optimization"], limit=1)):
            record = r
    finally:
        await adapter.aclose()

    assert record is not None
    normalized = adapter.normalize(record)
    assert normalized.title
    assert normalized.arxiv_id == record.source_native_id
