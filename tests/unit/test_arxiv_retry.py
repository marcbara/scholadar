"""arXiv retry, pacing, and client-lifecycle behavior with mocked transport."""

from __future__ import annotations

import time

import httpx
import pytest

from research_intel.sources.arxiv import ArxivAdapter
from research_intel.sources.base import SourceQuery

_EMPTY_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <opensearch:totalResults>0</opensearch:totalResults>
</feed>"""


async def test_retries_on_transient_5xx_then_succeeds(httpx_mock) -> None:
    httpx_mock.add_response(status_code=503)
    httpx_mock.add_response(status_code=200, text=_EMPTY_FEED)

    adapter = ArxivAdapter(min_request_interval=0)
    try:
        records = [r async for r in adapter.search(SourceQuery(topics=["x"]))]
    finally:
        await adapter.aclose()

    assert records == []
    assert len(httpx_mock.get_requests()) == 2


async def test_does_not_retry_non_retryable_4xx(httpx_mock) -> None:
    httpx_mock.add_response(status_code=400)

    adapter = ArxivAdapter(min_request_interval=0)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            async for _ in adapter.search(SourceQuery(topics=["x"])):
                pass
    finally:
        await adapter.aclose()

    assert len(httpx_mock.get_requests()) == 1


async def test_pacing_floor_is_enforced(httpx_mock) -> None:
    httpx_mock.add_response(status_code=200, text=_EMPTY_FEED)
    httpx_mock.add_response(status_code=200, text=_EMPTY_FEED)

    adapter = ArxivAdapter(min_request_interval=0.3)
    try:
        start = time.monotonic()
        await adapter._get({"search_query": "all:*"})
        await adapter._get({"search_query": "all:*"})
        elapsed = time.monotonic() - start
    finally:
        await adapter.aclose()

    # two calls with a 0.3s floor must take at least ~0.3s total, not be
    # fired back-to-back — this is what the arXiv API terms require
    assert elapsed >= 0.25


async def test_no_pacing_delay_when_interval_is_zero(httpx_mock) -> None:
    httpx_mock.add_response(status_code=200, text=_EMPTY_FEED)
    httpx_mock.add_response(status_code=200, text=_EMPTY_FEED)

    adapter = ArxivAdapter(min_request_interval=0)
    try:
        start = time.monotonic()
        await adapter._get({"search_query": "all:*"})
        await adapter._get({"search_query": "all:*"})
        elapsed = time.monotonic() - start
    finally:
        await adapter.aclose()

    assert elapsed < 0.25


async def test_watched_author_name_is_included_in_the_query(httpx_mock) -> None:
    httpx_mock.add_response(status_code=200, text=_EMPTY_FEED)

    adapter = ArxivAdapter(min_request_interval=0)
    try:
        async for _ in adapter.search(SourceQuery(author_name="Ada Researcher")):
            pass
    finally:
        await adapter.aclose()

    request = httpx_mock.get_requests()[0]
    assert request.url.params["search_query"] == 'au:"Ada Researcher"'


async def test_aclose_closes_an_owned_client() -> None:
    adapter = ArxivAdapter()
    assert adapter._owns_client is True
    await adapter.aclose()
    assert adapter._client.is_closed


async def test_aclose_does_not_close_an_externally_supplied_client() -> None:
    external_client = httpx.AsyncClient()
    adapter = ArxivAdapter(client=external_client)
    await adapter.aclose()
    assert external_client.is_closed is False
    await external_client.aclose()
