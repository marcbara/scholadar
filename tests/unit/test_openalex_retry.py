"""OpenAlex adapter retry/backoff and client-lifecycle behavior (review
finding P1-4). Uses pytest-httpx to mock transport-level responses — no real
network access."""

from __future__ import annotations

import httpx
import pytest

from research_intel.sources.base import SourceQuery
from research_intel.sources.openalex import OpenAlexAdapter

_EMPTY_PAGE = {"results": [], "meta": {"next_cursor": None}}


async def test_retries_on_429_then_succeeds(httpx_mock) -> None:
    httpx_mock.add_response(status_code=429, headers={"Retry-After": "0"})
    httpx_mock.add_response(status_code=200, json=_EMPTY_PAGE)

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        records = [r async for r in adapter.search(SourceQuery(topics=["x"]))]
    finally:
        await adapter.aclose()

    assert records == []
    assert len(httpx_mock.get_requests()) == 2


async def test_retries_on_transient_5xx_then_succeeds(httpx_mock) -> None:
    httpx_mock.add_response(status_code=503)
    httpx_mock.add_response(status_code=200, json=_EMPTY_PAGE)

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        records = [r async for r in adapter.search(SourceQuery(topics=["x"]))]
    finally:
        await adapter.aclose()

    assert records == []
    assert len(httpx_mock.get_requests()) == 2


async def test_does_not_retry_non_retryable_4xx(httpx_mock) -> None:
    httpx_mock.add_response(status_code=404)

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        with pytest.raises(httpx.HTTPStatusError):
            async for _ in adapter.search(SourceQuery(topics=["x"])):
                pass
    finally:
        await adapter.aclose()

    # a non-retryable client error must fail on the FIRST attempt, not retry
    assert len(httpx_mock.get_requests()) == 1


async def test_gives_up_after_max_attempts_on_persistent_429(httpx_mock) -> None:
    for _ in range(5):
        httpx_mock.add_response(status_code=429, headers={"Retry-After": "0"})

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        with pytest.raises(httpx.HTTPStatusError):
            async for _ in adapter.search(SourceQuery(topics=["x"])):
                pass
    finally:
        await adapter.aclose()

    assert len(httpx_mock.get_requests()) == 5


async def test_venue_filter_is_included_in_the_request(httpx_mock) -> None:
    httpx_mock.add_response(status_code=200, json=_EMPTY_PAGE)

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        async for _ in adapter.search(SourceQuery(venue="European Journal of Operational Research")):
            pass
    finally:
        await adapter.aclose()

    request = httpx_mock.get_requests()[0]
    assert "primary_location.source.display_name.search" in str(request.url)


async def test_exact_watched_author_filter_is_included_in_the_request(httpx_mock) -> None:
    httpx_mock.add_response(status_code=200, json=_EMPTY_PAGE)

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        async for _ in adapter.search(
            SourceQuery(author_name="Ada Researcher", author_openalex_id="A123")
        ):
            pass
    finally:
        await adapter.aclose()

    request = httpx_mock.get_requests()[0]
    assert "authorships.author.id%3AA123" in str(request.url)


async def test_fetch_by_ids_routes_browser_dois_through_the_doi_filter(httpx_mock) -> None:
    httpx_mock.add_response(status_code=200, json=_EMPTY_PAGE)
    httpx_mock.add_response(status_code=200, json=_EMPTY_PAGE)

    adapter = OpenAlexAdapter(mailto="test@example.com")
    try:
        records = [
            record
            async for record in adapter.fetch_by_ids(
                ["W123", "https://doi.org/10.1000/example"]
            )
        ]
    finally:
        await adapter.aclose()

    assert records == []
    urls = [str(request.url) for request in httpx_mock.get_requests()]
    assert any("openalex_id%3AW123" in url for url in urls)
    assert any("doi%3A10.1000%2Fexample" in url for url in urls)


async def test_aclose_closes_an_owned_client() -> None:
    adapter = OpenAlexAdapter(mailto="test@example.com")
    assert adapter._owns_client is True
    await adapter.aclose()
    assert adapter._client.is_closed


async def test_aclose_does_not_close_an_externally_supplied_client() -> None:
    external_client = httpx.AsyncClient()
    adapter = OpenAlexAdapter(mailto="test@example.com", client=external_client)
    await adapter.aclose()
    assert external_client.is_closed is False
    await external_client.aclose()
