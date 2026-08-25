"""arXiv implementation of the common source-adapter protocol.

Atom-XML API (export.arxiv.org), not JSON — parsed with the stdlib
xml.etree.ElementTree, no new dependency. Rate limiting is a HARD
requirement per arXiv's API terms (confirmed correct by human review): at
most one request per 3 seconds, no concurrent connections — enforced here
via an internal pacing lock, separate from and in addition to the
tenacity retry/backoff below (which handles failures, not baseline pacing).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from research_intel.log import get_logger
from research_intel.sources.base import (
    NormalizedAuthor,
    NormalizedPaper,
    NormalizedTopic,
    RawRecord,
    SourceQuery,
)

_BASE_URL = "https://export.arxiv.org/api/query"
# arXiv's documented base URL is http:// but the server now 301-redirects
# to https:// — found by the external contract test below (the exact
# category of drift it exists to catch), not by anything in the docs.
_MAX_RESULTS_PER_PAGE = 100
_MIN_REQUEST_INTERVAL_SECONDS = 3.0  # arXiv API terms: at most 1 request / 3s

_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_OPENSEARCH_NS = "{http://a9.com/-/spec/opensearch/1.1/}"

logger = get_logger(component="sources.arxiv")


def _is_retryable_http_error(exc: BaseException) -> bool:
    # Match OpenAlex: retry connection failures, timeouts, and 5xx responses,
    # but not permanent 4xx responses.
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return isinstance(exc, httpx.ConnectError | httpx.ReadTimeout | httpx.ConnectTimeout)


def _hash_payload(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_arxiv_id(entry_id_url: str) -> str:
    """arXiv Atom entry ids look like 'http://arxiv.org/abs/2501.01234v2' —
    strip the path prefix and the version suffix so the id matches the
    unversioned form OpenAlex's `ids.arxiv` field uses (required for
    strong-identifier merge across sources)."""
    native_id = entry_id_url.rsplit("/", 1)[-1]
    if "v" in native_id:
        base, _, version = native_id.rpartition("v")
        if version.isdigit():
            return base
    return native_id


def _entry_text(entry: ET.Element, tag: str) -> str | None:
    el = entry.find(f"{_ATOM_NS}{tag}")
    if el is None or el.text is None:
        return None
    return " ".join(el.text.split())  # collapse whitespace/newlines


def _entry_to_dict(entry: ET.Element) -> dict:
    """Parses one <entry> into a JSON-serializable dict — normalize() reads
    from this, not raw XML, matching the OpenAlex adapter's dict-payload
    pattern (RawRecord.payload is typed `dict`, persisted as JSONB)."""
    authors = []
    for author_el in entry.findall(f"{_ATOM_NS}author"):
        name_el = author_el.find(f"{_ATOM_NS}name")
        if name_el is not None and name_el.text:
            authors.append(" ".join(name_el.text.split()))

    categories = [c.get("term") for c in entry.findall(f"{_ATOM_NS}category") if c.get("term")]

    doi_el = entry.find(f"{_ARXIV_NS}doi")
    doi = " ".join(doi_el.text.split()) if doi_el is not None and doi_el.text else None

    return {
        "id": _entry_text(entry, "id") or "",
        "title": _entry_text(entry, "title"),
        "summary": _entry_text(entry, "summary"),
        "published": _entry_text(entry, "published"),
        "updated": _entry_text(entry, "updated"),
        "authors": authors,
        "categories": categories,
        "doi": doi,
    }


def _parse_feed(xml_text: str) -> tuple[list[dict], int | None]:
    """Returns (entries, total_results) — total_results from the OpenSearch
    namespace, when present, used to decide when pagination is exhausted."""
    root = ET.fromstring(xml_text)  # trusted arXiv API response, not user-supplied input
    entries = [_entry_to_dict(e) for e in root.findall(f"{_ATOM_NS}entry")]
    total_el = root.find(f"{_OPENSEARCH_NS}totalResults")
    total = int(total_el.text) if total_el is not None and total_el.text else None
    return entries, total


class ArxivAdapter:
    name = "arxiv"

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        min_request_interval: float = _MIN_REQUEST_INTERVAL_SECONDS,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._min_request_interval = min_request_interval
        self._pacing_lock = asyncio.Lock()
        self._last_request_at: float | None = None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> ArxivAdapter:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def _throttle(self) -> None:
        """Enforces the ≥3s-between-requests floor, regardless of success/
        failure — distinct from the retry/backoff below, which only fires
        on error."""
        async with self._pacing_lock:
            now = time.monotonic()
            if self._last_request_at is not None:
                elapsed = now - self._last_request_at
                remaining = self._min_request_interval - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)
            self._last_request_at = time.monotonic()

    @retry(
        retry=retry_if_exception(_is_retryable_http_error),
        stop=stop_after_attempt(5),
        wait=wait_exponential(multiplier=1, min=1, max=20),
        reraise=True,
    )
    async def _get(self, params: dict) -> str:
        await self._throttle()
        resp = await self._client.get(_BASE_URL, params=params)
        resp.raise_for_status()
        return resp.text

    async def _paginate(self, search_query: str, limit: int | None) -> AsyncIterator[RawRecord]:
        start = 0
        page_size = _MAX_RESULTS_PER_PAGE if limit is None else min(_MAX_RESULTS_PER_PAGE, limit)
        yielded = 0
        while True:
            xml_text = await self._get(
                {"search_query": search_query, "start": start, "max_results": page_size}
            )
            entries, _total = _parse_feed(xml_text)
            if not entries:
                return
            for entry in entries:
                if limit is not None and yielded >= limit:
                    return
                retrieved_at = datetime.now(UTC)
                yield RawRecord(
                    source=self.name,
                    source_native_id=_extract_arxiv_id(entry["id"]),
                    retrieved_at=retrieved_at,
                    payload=entry,
                    metadata_hash=_hash_payload(entry),
                )
                yielded += 1
            start += len(entries)
            if len(entries) < page_size:
                return  # short page = no more results

    async def search(self, query: SourceQuery) -> AsyncIterator[RawRecord]:
        # arXiv preprints have no journal venue — query.venue is not
        # applicable to this source and is silently ignored (unlike
        # OpenAlex, where an ignored filter would be a real gap).
        clauses = [f'all:"{topic}"' for topic in query.topics]
        if query.author_name:
            escaped_author = query.author_name.replace('"', '\\"')
            clauses.append(f'au:"{escaped_author}"')
        clauses = clauses or ["all:*"]
        search_query = " AND ".join(clauses)
        if query.date_from or query.date_to:
            start_str = f"{query.date_from.strftime('%Y%m%d')}0000" if query.date_from else "*"
            end_str = f"{query.date_to.strftime('%Y%m%d')}2359" if query.date_to else "*"
            search_query += f" AND submittedDate:[{start_str} TO {end_str}]"
        async for record in self._paginate(search_query, query.limit):
            yield record

    async def fetch_delta(self, since: datetime) -> AsyncIterator[RawRecord]:
        start_str = f"{since.strftime('%Y%m%d')}0000"
        search_query = f"all:* AND submittedDate:[{start_str} TO *]"
        async for record in self._paginate(search_query, limit=None):
            yield record

    async def fetch_by_ids(self, ids: list[str]) -> AsyncIterator[RawRecord]:
        batch_size = 50  # arXiv's id_list has no documented hard cap; stays consistent with OpenAlex's batching
        for i in range(0, len(ids), batch_size):
            batch = ids[i : i + batch_size]
            xml_text = await self._get(
                {"id_list": ",".join(batch), "max_results": len(batch)}
            )
            entries, _total = _parse_feed(xml_text)
            for entry in entries:
                retrieved_at = datetime.now(UTC)
                yield RawRecord(
                    source=self.name,
                    source_native_id=_extract_arxiv_id(entry["id"]),
                    retrieved_at=retrieved_at,
                    payload=entry,
                    metadata_hash=_hash_payload(entry),
                )

    def normalize(self, record: RawRecord) -> NormalizedPaper:
        data = record.payload

        title = (data.get("title") or "").strip()
        abstract = (data.get("summary") or "").strip() or None

        published = data.get("published")
        publication_date: date | None = date.fromisoformat(published[:10]) if published else None

        authors = [
            NormalizedAuthor(display_name=name, position=i)
            for i, name in enumerate(data.get("authors", []))
        ]
        topics = [
            NormalizedTopic(topic=category, source="arxiv")
            for category in data.get("categories", [])
        ]

        doi = data.get("doi")
        if doi:
            doi = doi.strip().lower()
        else:
            # arXiv-only records normally omit arxiv:doi because that Atom
            # element means a later journal DOI. OpenAlex nevertheless
            # identifies the same preprint through DataCite's canonical
            # 10.48550/arXiv.<id> DOI, so synthesize that strong mapping for
            # deterministic cross-source reconciliation.
            doi = f"10.48550/arxiv.{record.source_native_id.lower()}"

        return NormalizedPaper(
            title=title,
            abstract=abstract,
            publication_date=publication_date,
            venue=None,  # preprints have no venue
            doi=doi,
            arxiv_id=record.source_native_id,
            openalex_id=None,  # only ever set by the OpenAlex adapter
            source_url=data.get("id"),
            authors=authors,
            topics=topics,
            referenced_ids=[],  # arXiv's API does not provide a references list
            cited_by_count=None,  # arXiv does not track citation counts
            extra={},
        )
