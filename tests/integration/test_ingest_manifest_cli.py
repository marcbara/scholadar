from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from research_intel import cli
from research_intel.config import (
    DatabaseConfig,
    LimitsConfig,
    ModelsConfig,
    ModelSpec,
    OpenAlexSourceConfig,
    OutputConfig,
    PricingConfig,
    Settings,
    SimpleSourceConfig,
    SourcesConfig,
    SystemConfig,
)
from research_intel.models.paper import Paper
from research_intel.sources.base import NormalizedPaper, RawRecord

pytestmark = pytest.mark.integration
runner = CliRunner()


def _settings() -> Settings:
    return Settings(
        system=SystemConfig(timezone="UTC", master_seed=1),
        database=DatabaseConfig(url_env="TEST_DATABASE_URL"),
        sources=SourcesConfig(
            openalex=OpenAlexSourceConfig(enabled=True, mailto="test@example.com"),
            arxiv=SimpleSourceConfig(enabled=False),
            crossref=SimpleSourceConfig(enabled=False),
            openreview=SimpleSourceConfig(enabled=False),
        ),
        models=ModelsConfig(
            cheap=ModelSpec(provider="anthropic", model="mock-cheap", kind="mock"),
            strong=ModelSpec(provider="anthropic", model="mock-strong", kind="mock"),
        ),
        pricing=PricingConfig(anthropic={}),
        limits=LimitsConfig(
            max_daily_llm_cost_eur=100,
            max_monthly_llm_cost_eur=1000,
            max_frontier_calls_per_day=10,
        ),
        output=OutputConfig(base_dir="output"),
    )


class FakeAdapter:
    name = "openalex"

    def __init__(self, known: dict[str, RawRecord]) -> None:
        self.known = known

    async def fetch_by_ids(self, ids: list[str]) -> AsyncIterator[RawRecord]:
        for source_id in ids:
            if source_id in self.known:
                yield self.known[source_id]

    def normalize(self, record: RawRecord) -> NormalizedPaper:
        return NormalizedPaper(
            title=str(record.payload["title"]),
            abstract=str(record.payload["abstract"]),
            publication_date=None,
            venue=None,
            doi=None,
            arxiv_id=None,
            openalex_id=record.source_native_id,
            source_url=None,
            authors=[],
            topics=[],
            referenced_ids=[],
            cited_by_count=None,
        )

    async def aclose(self) -> None:
        pass


def _raw(source_id: str) -> RawRecord:
    return RawRecord(
        source="openalex",
        source_native_id=source_id,
        retrieved_at=datetime.now(UTC),
        payload={"title": f"Paper {source_id}", "abstract": "A useful abstract."},
        metadata_hash=f"hash-{source_id}",
    )


@pytest.fixture(autouse=True)
def _patch_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "load_settings", lambda path: _settings())
    monkeypatch.setattr(cli, "configure_logging", lambda: None)


def test_manifest_accepts_an_arbitrary_targeted_corpus(
    session_factory, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    fake = FakeAdapter({"W1": _raw("W1"), "W2": _raw("W2")})
    monkeypatch.setattr(cli, "OpenAlexAdapter", lambda **kwargs: fake)
    path = tmp_path / "manifest.yaml"
    path.write_text(
        "papers:\n"
        "  - label: first\n    sources: [{source: openalex, id: W1}]\n"
        "  - label: second\n    sources: [{source: openalex, id: W2}]\n",
        encoding="utf-8",
    )
    result = runner.invoke(cli.app, ["ingest-manifest", str(path)])
    assert result.exit_code == 0, result.output
    assert "entries=2" in result.output
    with session_factory() as session:
        assert len(list(session.execute(select(Paper)).scalars())) == 2


def test_manifest_unresolved_id_fails_without_fabricating_a_paper(
    session_factory, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    fake = FakeAdapter({})
    monkeypatch.setattr(cli, "OpenAlexAdapter", lambda **kwargs: fake)
    path = tmp_path / "manifest.yaml"
    path.write_text(
        "papers:\n  - label: missing\n    sources: [{source: openalex, id: W404}]\n",
        encoding="utf-8",
    )
    result = runner.invoke(cli.app, ["ingest-manifest", str(path)])
    assert result.exit_code == 1
    assert "unresolved_source_ids=1" in result.output
    with session_factory() as session:
        assert session.execute(select(Paper)).scalars().first() is None
