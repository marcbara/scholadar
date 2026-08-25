"""OpenAlex bibliographic adapter.

Normalizes works, authors, topics, and references from one API and uses cursor
pagination for both backfill and incremental discovery.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from research_intel.log import get_logger
from research_intel.sources.base import (
    NormalizedAuthor,
    NormalizedPaper,
    NormalizedTopic,
    RawRecord,
    SourceQuery,
)

_BASE_URL = "https://api.openalex.org/works"
# Per https://help.openalex.org/api/get-lists-of-entities the parameter is
# OpenAlex expects snake_case `per_page` and caps it at 100. The live contract
# test guards against parameter drift that the API may otherwise silently clamp.
_PER_PAGE = 100

logger = get_logger(component="sources.openalex")


def _is_retryable_http_error(exc: BaseException) -> bool:
    # Retryable: 429 (rate limit) and 5xx (transient server-side failure).
    # NOT retryable: 4xx other than 429 (bad request, not found, etc.) —
    # retrying those would just repeat the same permanent failure.
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return isinstance(exc, httpx.ConnectError | httpx.ReadTimeout | httpx.ConnectTimeout)


def _hash_payload(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _strip_openalex_prefix(openalex_url_id: str) -> str:
    # OpenAlex ids are full URLs, e.g. "https://openalex.org/W123"; we store
    # the bare id as source_native_id.
    return openalex_url_id.rsplit("/", 1)[-1]


def _wait_for_retry(retry_state) -> float:
    """Honor a 429's Retry-After header when present; otherwise exponential
    backoff."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
        retry_after = exc.response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                return float(retry_after)
            except ValueError:
                pass
    return wait_exponential(multiplier=1, min=1, max=20)(retry_state)


class OpenAlexAdapter:
    name = "openalex"

    def __init__(self, mailto: str, client: httpx.AsyncClient | None = None) -> None:
        self._mailto = mailto
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)

    async def aclose(self) -> None:
        """Close the owned client; externally supplied clients remain caller-owned."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OpenAlexAdapter:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    @retry(
        retry=retry_if_exception(_is_retryable_http_error),
        stop=stop_after_attempt(5),
        wait=_wait_for_retry,
        reraise=True,
    )
    async def _get(self, params: dict) -> dict:
        resp = await self._client.get(_BASE_URL, params=params)
        resp.raise_for_status()
        return resp.json()

    async def _paginate(self, params: dict) -> AsyncIterator[RawRecord]:
        cursor = "*"
        base_params = {**params, "per_page": _PER_PAGE, "mailto": self._mailto}
        while cursor:
            body = await self._get({**base_params, "cursor": cursor})
            for work in body.get("results", []):
                retrieved_at = datetime.now(UTC)
                yield RawRecord(
                    source=self.name,
                    source_native_id=_strip_openalex_prefix(work["id"]),
                    retrieved_at=retrieved_at,
                    payload=work,
                    metadata_hash=_hash_payload(work),
                    schema_version=body.get("meta", {}).get("db_schema_version"),
                )
            cursor = body.get("meta", {}).get("next_cursor")

    async def search(self, query: SourceQuery) -> AsyncIterator[RawRecord]:
        filters = []
        if query.date_from:
            filters.append(f"from_publication_date:{query.date_from.isoformat()}")
        if query.date_to:
            filters.append(f"to_publication_date:{query.date_to.isoformat()}")
        if query.venue:
            # OpenAlex supports a venue-name search filter directly.
            escaped = query.venue.replace('"', '\\"')
            filters.append(f'primary_location.source.display_name.search:"{escaped}"')
        if query.author_openalex_id:
            filters.append(f"authorships.author.id:{query.author_openalex_id}")
        elif query.author_name:
            escaped = query.author_name.replace('"', '\\"')
            filters.append(f'authorships.author.display_name.search:"{escaped}"')
        params: dict = {}
        if query.topics:
            params["search"] = " ".join(query.topics)
        if filters:
            params["filter"] = ",".join(filters)
        count = 0
        async for record in self._paginate(params):
            if query.limit is not None and count >= query.limit:
                return
            yield record
            count += 1

    async def fetch_delta(self, since: datetime) -> AsyncIterator[RawRecord]:
        params = {"filter": f"from_updated_date:{since.date().isoformat()}"}
        async for record in self._paginate(params):
            yield record

    async def fetch_by_ids(self, ids: list[str]) -> AsyncIterator[RawRecord]:
        # OpenAlex supports OR-filtering by id in batches. Browser-created
        # reference manifests may also carry DOI URLs; query those through the
        # DOI filter while preserving OpenAlex W ids as the stored native ids.
        batch_size = 50
        openalex_ids = [
            value for value in ids if not value.lower().startswith(("10.", "https://doi.org/"))
        ]
        dois = [
            value.split("doi.org/", 1)[-1]
            for value in ids
            if value.lower().startswith(("10.", "https://doi.org/"))
        ]
        for field, values in (("openalex_id", openalex_ids), ("doi", dois)):
            for i in range(0, len(values), batch_size):
                batch = values[i : i + batch_size]
                params = {"filter": f"{field}:{'|'.join(batch)}"}
                async for record in self._paginate(params):
                    yield record

    def normalize(self, record: RawRecord) -> NormalizedPaper:
        work = record.payload

        authors: list[NormalizedAuthor] = []
        for pos, authorship in enumerate(work.get("authorships") or []):
            if not authorship:
                continue
            author = authorship.get("author") or {}
            authors.append(
                NormalizedAuthor(
                    display_name=author.get("display_name", "unknown"),
                    openalex_id=(
                        _strip_openalex_prefix(author["id"]) if author.get("id") else None
                    ),
                    orcid=author.get("orcid"),
                    position=pos,
                )
            )

        topics: list[NormalizedTopic] = []
        for topic in work.get("topics") or []:
            if not topic:
                continue
            topics.append(
                NormalizedTopic(
                    topic=topic.get("display_name", ""),
                    source="openalex",
                    score=topic.get("score"),
                )
            )

        referenced_ids = [
            _strip_openalex_prefix(ref) for ref in (work.get("referenced_works") or [])
        ]

        pub_date_str = work.get("publication_date")
        publication_date: date | None = (
            date.fromisoformat(pub_date_str) if pub_date_str else None
        )

        doi = work.get("doi")
        if doi:
            doi = doi.removeprefix("https://doi.org/").lower()

        ids = work.get("ids") or {}
        arxiv_id = ids.get("arxiv")
        if arxiv_id:
            # OpenAlex may return the arXiv id as a URL rather than the bare
            # source-native id stored by ArxivAdapter.
            arxiv_id = _strip_openalex_prefix(arxiv_id).removeprefix("arXiv:")
        elif doi and doi.startswith("10.48550/arxiv."):
            # OpenAlex commonly exposes arXiv-only works through their
            # DataCite DOI but omits ids.arxiv entirely. The DOI suffix is a
            # validated cross-source mapping and is therefore safe to use as
            # the strong arXiv identifier.
            arxiv_id = doi.removeprefix("10.48550/arxiv.")

        primary_source = ((work.get("primary_location") or {}).get("source") or {})

        return NormalizedPaper(
            title=work.get("title") or work.get("display_name") or "",
            abstract=_reconstruct_abstract(work.get("abstract_inverted_index")),
            publication_date=publication_date,
            venue=primary_source.get("display_name"),
            doi=doi,
            arxiv_id=arxiv_id,
            openalex_id=record.source_native_id,
            source_url=work.get("id"),
            authors=authors,
            topics=topics,
            referenced_ids=referenced_ids,
            cited_by_count=work.get("cited_by_count"),
            extra={"openalex_type": work.get("type")},
        )


def _reconstruct_abstract(inverted_index: dict | None) -> str | None:
    """OpenAlex returns abstracts as an inverted index (word -> positions)
    for copyright reasons; reconstruct plain text."""
    if not inverted_index:
        return None
    positions: dict[int, str] = {}
    for word, idxs in inverted_index.items():
        for idx in idxs:
            positions[idx] = word
    if not positions:
        return None
    return " ".join(positions[i] for i in sorted(positions))
