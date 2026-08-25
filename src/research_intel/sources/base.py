"""Common source-adapter interface.

`normalize()` is a pure function — no I/O — so it is separately unit-testable
against recorded fixtures. `RawRecord`s are persisted by the ingest pipeline
BEFORE normalization runs; a normalizer bug must never lose retrieved data.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


@dataclass(frozen=True)
class RawRecord:
    """Exactly what the provider returned, plus retrieval provenance."""

    source: str
    source_native_id: str
    retrieved_at: datetime
    payload: dict
    metadata_hash: str
    schema_version: str | None = None


@dataclass(frozen=True)
class NormalizedAuthor:
    display_name: str
    openalex_id: str | None = None
    orcid: str | None = None
    position: int | None = None


@dataclass(frozen=True)
class NormalizedTopic:
    topic: str
    source: str
    score: float | None = None


@dataclass(frozen=True)
class NormalizedPaper:
    """Provider-independent view; produced by an adapter's normalize()."""

    title: str
    abstract: str | None
    publication_date: date | None
    venue: str | None
    doi: str | None  # lowercase, no https://doi.org/ prefix
    arxiv_id: str | None
    openalex_id: str | None
    source_url: str | None
    authors: list[NormalizedAuthor]
    topics: list[NormalizedTopic]
    referenced_ids: list[str]  # provider-native ids of references
    cited_by_count: int | None
    extra: dict = field(default_factory=dict)  # provider-specific leftovers


@dataclass(frozen=True)
class SourceQuery:
    """Filtered retrieval parameters. Each adapter maps this to its own API."""

    topics: list[str] = field(default_factory=list)
    author_name: str | None = None
    author_openalex_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    venue: str | None = None
    limit: int | None = None
    # Explainability metadata used by the runner; adapters do not transmit it.
    origin: str = "profile"


class SourceAdapter(Protocol):
    name: str

    def search(self, query: SourceQuery) -> AsyncIterator[RawRecord]:
        """Filtered retrieval for backfill of the curated corpus. Handles
        pagination/cursors internally."""
        ...

    def fetch_delta(self, since: datetime) -> AsyncIterator[RawRecord]:
        """Incremental retrieval of new/updated records for daily runs."""
        ...

    def fetch_by_ids(self, ids: list[str]) -> AsyncIterator[RawRecord]:
        """Exact lookup by provider-native ids, e.g. citation expansion."""
        ...

    def normalize(self, record: RawRecord) -> NormalizedPaper:
        """Pure function, no I/O — separately testable against fixtures."""
        ...

    async def aclose(self) -> None:
        """Closes any owned network client. No-op if the client was supplied
        externally by the caller."""
        ...


# AdapterRegistry: a paper merged from two different
# sources (e.g. OpenAlex + arXiv) needs the RIGHT adapter to re-derive each
# source's current state when reconciling relationships
# (ingest/normalize.py's _gather_cross_source_state) — using a single
# adapter for every source would parse cross-source payloads incorrectly.
# Keyed by SourceAdapter.name.
AdapterRegistry = dict[str, SourceAdapter]


def resolve_adapter(registry: AdapterRegistry, source: str) -> SourceAdapter:
    adapter = registry.get(source)
    if adapter is None:
        raise ValueError(
            f"No adapter registered for source '{source}'. Registered sources: "
            f"{sorted(registry)}"
        )
    return adapter
