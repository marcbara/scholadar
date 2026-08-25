"""Generic manifest of explicit paper identifiers.

One entry represents one canonical paper and may carry identifiers from more
than one source. Manifests are useful for targeted ingestion, radar runs, and
optional full-text acquisition; they have no fixed corpus size or calibration
categories.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.models.paper import Paper, PaperSource

SUPPORTED_SOURCES = ("openalex", "arxiv")


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    id: str

    @field_validator("source")
    @classmethod
    def _source_supported(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in SUPPORTED_SOURCES:
            raise ValueError(f"unsupported source {value!r}; expected one of {SUPPORTED_SOURCES}")
        return value

    @field_validator("id")
    @classmethod
    def _id_not_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("source id must not be empty")
        return value


class ManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    category: str | None = None
    sources: list[SourceRef] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_id_per_source(self) -> ManifestEntry:
        sources = [reference.source for reference in self.sources]
        if len(sources) != len(set(sources)):
            raise ValueError(f"manifest entry {self.label!r} lists a source more than once")
        return self

    def id_for(self, source: str) -> str | None:
        return next((reference.id for reference in self.sources if reference.source == source), None)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    papers: list[ManifestEntry] = Field(default_factory=list)


def load_manifest(path: str | Path) -> Manifest:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return Manifest.model_validate(raw)


def resolve_entry_paper_id(session: Session, entry: ManifestEntry) -> int | None:
    for reference in entry.sources:
        if reference.source == "openalex" and reference.id.lower().startswith(
            ("10.", "https://doi.org/")
        ):
            doi = reference.id.lower().removeprefix("https://doi.org/")
            paper_id = session.execute(select(Paper.id).where(Paper.doi == doi)).scalar_one_or_none()
            if paper_id is not None:
                return paper_id
        paper_id = session.execute(
            select(PaperSource.paper_id).where(
                PaperSource.source == reference.source,
                PaperSource.source_native_id == reference.id,
            )
        ).scalar_one_or_none()
        if paper_id is not None:
            return paper_id
        column = Paper.openalex_id if reference.source == "openalex" else Paper.arxiv_id
        paper_id = session.execute(select(Paper.id).where(column == reference.id)).scalar_one_or_none()
        if paper_id is not None:
            return paper_id
    return None


def resolve_manifest_paper_ids(session: Session, manifest: Manifest) -> set[int]:
    return {
        paper_id
        for entry in manifest.papers
        if (paper_id := resolve_entry_paper_id(session, entry)) is not None
    }
