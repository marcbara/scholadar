"""Integration tests for `scholadar run --profile <slug>` (BACKLOG.md
P0 "One-command useful radar") — the five acceptance scenarios plus the
reference-exclusion invariant, driven through the real CLI with fake source
adapters and a mock LLM provider so no network or paid model call happens.
"""

from __future__ import annotations

import hashlib
import json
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
from research_intel.llm.base import LLMRequest, LLMResponse, validate_structured_json
from research_intel.llm.mock_provider import MockProvider
from research_intel.models.paper import Paper
from research_intel.models.radar import (
    Finding,
    IdeaFeedback,
    IdeaSeed,
    PaperFeedback,
    ProfileCheckpoint,
    ProfileReferencePaper,
)
from research_intel.sources.base import (
    NormalizedAuthor,
    NormalizedPaper,
    NormalizedTopic,
    RawRecord,
    SourceQuery,
)

pytestmark = pytest.mark.integration
runner = CliRunner()

DIGEST_JSON = json.dumps(
    {
        "problem": "The authors study state-dependent search decisions.",
        "proposed_approach": "The authors propose selecting operators from learned state signals.",
        "core_mechanism": "A learned policy maps search state to an operator.",
        "main_claims": ["The authors report improved search efficiency."],
        "methods_or_objects": ["operator selection policy"],
        "application_domains": ["combinatorial optimization"],
        "uncertainties": ["The abstract does not describe behavior outside the tested domain."],
        "confidence": "medium",
    }
)
IMPACT_JSON = json.dumps(
    {
        "relevance": "direct",
        "impact_types": ["method", "opportunity"],
        "why_it_matters": "It directly informs the profile's operator-selection question.",
        "connections": ["Uses the state-dependent signal in the current hypothesis."],
        "usable_elements": ["operator selection policy"],
        "idea_hooks": ["Test the policy with uncertainty-aware state features."],
        "recommended_action": "use",
        "confidence": "high",
    }
)


def _settings(*, arxiv_enabled: bool = False) -> Settings:
    return Settings(
        system=SystemConfig(timezone="UTC", master_seed=1),
        database=DatabaseConfig(url_env="TEST_DATABASE_URL"),
        sources=SourcesConfig(
            openalex=OpenAlexSourceConfig(enabled=True, mailto="test@example.com"),
            arxiv=SimpleSourceConfig(enabled=arxiv_enabled),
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
            max_frontier_calls_per_day=100,
        ),
        output=OutputConfig(base_dir="output"),
    )


def _raw(
    native_id: str,
    title: str,
    *,
    authors: list[tuple[str, str | None]] | None = None,
    topics: list[str] | None = None,
    venue: str | None = None,
) -> RawRecord:
    payload = {
        "title": title,
        "abstract": f"Abstract for {title}.",
        "authors": authors or [],
        "topics": topics or [],
        "venue": venue,
    }
    return RawRecord(
        source="openalex",
        source_native_id=native_id,
        retrieved_at=datetime.now(UTC),
        payload=payload,
        metadata_hash=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
    )


class FakeOpenAlexAdapter:
    """`known` backs fetch_by_ids (the reference manifest); `discoverable`
    backs search (bounded incremental discovery) — a fixed list regardless of
    query, which is enough to exercise idempotent re-discovery on a second
    run without needing to fake OpenAlex's actual date filtering."""

    name = "openalex"

    def __init__(
        self,
        known: dict[str, RawRecord] | None = None,
        discoverable: list[RawRecord] | None = None,
        search_error: Exception | None = None,
    ) -> None:
        self.known = known or {}
        self.discoverable = discoverable or []
        self.search_error = search_error
        self.queries: list[SourceQuery] = []

    async def fetch_by_ids(self, ids: list[str]) -> AsyncIterator[RawRecord]:
        for source_id in ids:
            if source_id in self.known:
                yield self.known[source_id]

    async def search(self, query: SourceQuery) -> AsyncIterator[RawRecord]:
        self.queries.append(query)
        if self.search_error is not None:
            raise self.search_error
        for record in self.discoverable:
            yield record

    def normalize(self, record: RawRecord) -> NormalizedPaper:
        return NormalizedPaper(
            title=str(record.payload["title"]),
            abstract=str(record.payload["abstract"]),
            publication_date=None,
            venue=record.payload.get("venue"),
            doi=None,
            arxiv_id=None,
            openalex_id=record.source_native_id,
            source_url=None,
            authors=[
                NormalizedAuthor(display_name=name, openalex_id=openalex_id, position=index)
                for index, (name, openalex_id) in enumerate(record.payload.get("authors", []))
            ],
            topics=[
                NormalizedTopic(topic=topic, source="openalex", score=1.0)
                for topic in record.payload.get("topics", [])
            ],
            referenced_ids=[],
            cited_by_count=None,
        )

    async def aclose(self) -> None:
        pass


class FailingArxivAdapter:
    name = "arxiv"

    async def fetch_by_ids(self, ids: list[str]) -> AsyncIterator[RawRecord]:
        if False:
            yield  # pragma: no cover - makes this an async iterator

    async def search(self, query: SourceQuery) -> AsyncIterator[RawRecord]:
        raise RuntimeError("simulated arxiv outage")
        if False:
            yield  # pragma: no cover - makes this an async iterator

    def normalize(self, record: RawRecord) -> NormalizedPaper:
        raise AssertionError("a failing adapter must not normalize")

    async def aclose(self) -> None:
        pass


class IdeaGeneratingProvider:
    """Wraps MockProvider for paper_digest/paper_impact; for idea_mixer,
    looks up two real Finding rows from different papers straight from the
    DB (the mixer prompt embeds a dynamic finding-id payload no canned JSON
    fixture could reference in advance) and returns a validly-sourced idea."""

    name = "mock"

    def __init__(self, session_factory) -> None:
        self._inner = MockProvider({"paper_digest": DIGEST_JSON, "paper_impact": IMPACT_JSON})
        self._session_factory = session_factory
        self.calls = self._inner.calls

    async def generate(self, request: LLMRequest) -> LLMResponse:
        if request.prompt_id != "idea_mixer":
            return await self._inner.generate(request)
        with self._session_factory() as session:
            rows = session.execute(
                select(Finding.id, Finding.paper_id).order_by(Finding.paper_id, Finding.id)
            ).all()
        by_paper: dict[int, int] = {}
        for finding_id, paper_id in rows:
            by_paper.setdefault(paper_id, finding_id)
        finding_ids = list(by_paper.values())[:2]
        idea_json = json.dumps(
            {
                "ideas": [
                    {
                        "title": "Uncertainty-aware operator selection",
                        "research_question": "Do uncertainty-aware signals improve operator selection?",
                        "mechanism": "Gate state-dependent operator choices with calibrated uncertainty.",
                        "why_it_might_work": "The sourced papers expose complementary control signals.",
                        "first_test": "Add one uncertainty feature to a small operator-selection baseline.",
                        "main_uncertainty": "Calibration may fail under distribution shift.",
                        "expected_value": "Tests whether uncertainty helps inside the search loop.",
                        "source_summary": "Combines learned operator choice with uncertainty awareness.",
                        "confidence": "medium",
                        "sources": [
                            {"finding_id": finding_ids[0], "role": "method"},
                            {"finding_id": finding_ids[1], "role": "inspiration"},
                        ],
                    }
                ]
            }
            if len(finding_ids) >= 2
            else {"ideas": []}
        )
        parsed = None
        status = "ok"
        if request.response_schema is not None:
            try:
                parsed = validate_structured_json(request.response_schema, idea_json)
            except Exception:  # noqa: BLE001 - fall through to schema_invalid like a real provider
                status = "schema_invalid"
        return LLMResponse(
            text=idea_json,
            parsed=parsed,
            input_tokens=1,
            output_tokens=1,
            cost_eur=0.0,
            provider=self.name,
            model=request.model,
            cached=False,
            status=status,
            attempts=[{"text": idea_json, "outcome": status}],
        )


@pytest.fixture(autouse=True)
def _patch_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "load_settings", lambda path: _settings())
    monkeypatch.setattr(cli, "configure_logging", lambda: None)


def _write_profile(
    tmp_path,
    slug: str,
    monkeypatch: pytest.MonkeyPatch,
    reference_manifest_path=None,
    keywords: list[str] | None = None,
) -> None:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(exist_ok=True)
    lines = [
        f"slug: {slug}",
        f"name: Profile {slug}",
        "description: A test research line.",
        "research_questions:",
        "  - Can state signals improve search decisions?",
        "domains:",
        "  - combinatorial optimization",
        "keywords:",
    ]
    lines.extend(f"  - {keyword}" for keyword in (keywords or ["operator selection"]))
    if reference_manifest_path is not None:
        lines.append(f"reference_manifest: {reference_manifest_path}")
    (profiles_dir / f"{slug}.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(cli, "PROFILES_DIR", profiles_dir)


def _write_manifest(tmp_path, name: str, entries: list[str]) -> str:
    path = tmp_path / name
    body = ["papers:"]
    for native_id in entries:
        body.append(f"  - label: {native_id}")
        body.append(f"    sources: [{{source: openalex, id: {native_id}}}]")
    path.write_text("\n".join(body) + "\n", encoding="utf-8")
    return str(path)


def _run(profile: str, adapter: FakeOpenAlexAdapter, monkeypatch: pytest.MonkeyPatch, session_factory):
    monkeypatch.setattr(cli, "OpenAlexAdapter", lambda **kwargs: adapter)
    monkeypatch.setattr(cli, "_build_llm_provider", lambda settings, sf: IdeaGeneratingProvider(sf))
    return runner.invoke(cli.app, ["run", "--profile", profile])


def test_profile_with_reference_manifest_excludes_it_from_the_report(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    manifest_path = _write_manifest(tmp_path, "seed.yaml", ["W1"])
    _write_profile(tmp_path, "reference-line", monkeypatch, reference_manifest_path=manifest_path)
    adapter = FakeOpenAlexAdapter(
        known={"W1": _raw("W1", "Known Reference Paper")},
        discoverable=[_raw("W2", "Newly Discovered Paper")],
    )
    result = _run("reference-line", adapter, monkeypatch, session_factory)
    assert result.exit_code == 0, result.output
    assert "status=completed" in result.output

    with session_factory() as session:
        reference_paper = session.execute(
            select(Paper).where(Paper.title == "Known Reference Paper")
        ).scalars().first()
        discovered_paper = session.execute(
            select(Paper).where(Paper.title == "Newly Discovered Paper")
        ).scalars().first()
        assert reference_paper is not None and discovered_paper is not None
        refs = list(session.execute(select(ProfileReferencePaper)).scalars())
        assert {row.paper_id for row in refs} == {reference_paper.id}
        checkpoint = session.execute(select(ProfileCheckpoint)).scalars().first()
        assert checkpoint is not None

    report_text = _latest_report_text(result.output)
    attention_section = report_text.split("## New idea seeds")[0]
    assert "Newly Discovered Paper" in attention_section
    assert "Known Reference Paper" not in attention_section


def test_a_different_profile_and_reference_manifest_uses_no_domain_specific_code(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    manifest_path = _write_manifest(tmp_path, "other-seed.yaml", ["X1"])
    _write_profile(tmp_path, "other-line", monkeypatch, reference_manifest_path=manifest_path)
    adapter = FakeOpenAlexAdapter(
        known={"X1": _raw("X1", "Other Line Reference")},
        discoverable=[_raw("X2", "Other Line Discovery")],
    )
    result = _run("other-line", adapter, monkeypatch, session_factory)
    assert result.exit_code == 0, result.output
    report_text = _latest_report_text(result.output)
    attention_section = report_text.split("## New idea seeds")[0]
    assert "Other Line Discovery" in attention_section
    assert "Other Line Reference" not in attention_section


def test_profile_starting_with_no_reference_papers(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    _write_profile(tmp_path, "zero-start", monkeypatch, reference_manifest_path=None)
    adapter = FakeOpenAlexAdapter(discoverable=[_raw("Z1", "Zero Start Discovery")])
    result = _run("zero-start", adapter, monkeypatch, session_factory)
    assert result.exit_code == 0, result.output
    with session_factory() as session:
        assert session.execute(select(ProfileReferencePaper)).scalars().first() is None
    report_text = _latest_report_text(result.output)
    assert "Zero Start Discovery" in report_text


def test_second_unchanged_run_makes_no_new_papers_or_llm_calls(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    _write_profile(tmp_path, "steady", monkeypatch, reference_manifest_path=None)
    adapter = FakeOpenAlexAdapter(discoverable=[_raw("S1", "Steady Discovery")])

    monkeypatch.setattr(cli, "OpenAlexAdapter", lambda **kwargs: adapter)
    provider_holder: dict[str, IdeaGeneratingProvider] = {}

    def _provider_factory(settings, sf):
        provider_holder["provider"] = IdeaGeneratingProvider(sf)
        return provider_holder["provider"]

    monkeypatch.setattr(cli, "_build_llm_provider", _provider_factory)

    first = runner.invoke(cli.app, ["run", "--profile", "steady"])
    assert first.exit_code == 0, first.output
    first_calls = len(provider_holder["provider"].calls)
    assert first_calls > 0

    second = runner.invoke(cli.app, ["run", "--profile", "steady"])
    assert second.exit_code == 0, second.output
    second_calls = len(provider_holder["provider"].calls)
    assert second_calls == 0, "an unchanged run must make no new LLM calls"

    with session_factory() as session:
        papers = list(session.execute(select(Paper)).scalars())
        assert len(papers) == 1, "re-discovering the same paper must not duplicate it"


def test_failure_does_not_advance_the_checkpoint(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    _write_profile(tmp_path, "flaky", monkeypatch, reference_manifest_path=None)
    adapter = FakeOpenAlexAdapter(search_error=RuntimeError("simulated source outage"))
    result = _run("flaky", adapter, monkeypatch, session_factory)
    assert result.exit_code == 1
    assert "RuntimeError" in (result.output + str(result.exception))
    with session_factory() as session:
        assert session.execute(select(ProfileCheckpoint)).scalars().first() is None


def test_a_genuinely_new_relevant_paper_is_reported_and_can_seed_an_idea(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    manifest_path = _write_manifest(tmp_path, "idea-seed.yaml", ["I1"])
    _write_profile(tmp_path, "idea-line", monkeypatch, reference_manifest_path=manifest_path)
    adapter = FakeOpenAlexAdapter(
        known={"I1": _raw("I1", "Idea Reference Paper")},
        discoverable=[_raw("I2", "Idea New Paper")],
    )
    result = _run("idea-line", adapter, monkeypatch, session_factory)
    assert result.exit_code == 0, result.output
    with session_factory() as session:
        ideas = list(session.execute(select(IdeaSeed)).scalars())
        assert len(ideas) == 1
    report_text = _latest_report_text(result.output)
    assert "Uncertainty-aware operator selection" in report_text


def test_discovery_uses_bounded_independent_queries_and_deduplicates_results(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    keywords = [f"research topic {number}" for number in range(1, 8)]
    _write_profile(tmp_path, "query-shape", monkeypatch, keywords=keywords)
    adapter = FakeOpenAlexAdapter(discoverable=[_raw("Q1", "Repeated Across Queries")])

    result = _run("query-shape", adapter, monkeypatch, session_factory)

    assert result.exit_code == 0, result.output
    assert [query.topics for query in adapter.queries] == [[term] for term in keywords[:5]]
    assert sum(query.limit or 0 for query in adapter.queries) == 25
    with session_factory() as session:
        assert len(list(session.execute(select(Paper)).scalars())) == 1
    assert "'discovered_records': 1" in result.output


def test_arxiv_failure_keeps_openalex_results_and_completes_with_a_warning(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    _write_profile(tmp_path, "secondary-failure", monkeypatch)
    openalex = FakeOpenAlexAdapter(discoverable=[_raw("OA1", "OpenAlex Result")])
    arxiv = FailingArxivAdapter()
    monkeypatch.setattr(cli, "load_settings", lambda path: _settings(arxiv_enabled=True))
    monkeypatch.setattr(cli, "ArxivAdapter", lambda: arxiv)

    result = _run("secondary-failure", openalex, monkeypatch, session_factory)

    assert result.exit_code == 0, result.output
    assert "'source_warnings': ['arxiv']" in result.output
    with session_factory() as session:
        assert session.execute(select(ProfileCheckpoint)).scalars().first() is not None
        assert session.execute(select(Paper).where(Paper.title == "OpenAlex Result")).scalar_one()
    report_text = _latest_report_text(result.output)
    assert "arxiv did not complete" in report_text


def test_review_persists_profile_feedback_and_resolved_paper_stays_resolved(
    tmp_path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    manifest_path = _write_manifest(tmp_path, "review-seed.yaml", ["R1"])
    _write_profile(tmp_path, "review-line", monkeypatch, reference_manifest_path=manifest_path)
    adapter = FakeOpenAlexAdapter(
        known={"R1": _raw("R1", "Review Reference")},
        discoverable=[
            _raw(
                "R2",
                "Review Discovery",
                authors=[("Ada Researcher", "A123")],
                topics=["Adaptive Search"],
                venue="Journal of Useful Work",
            )
        ],
    )
    monkeypatch.setattr(cli, "OpenAlexAdapter", lambda **kwargs: adapter)
    provider_holder: dict[str, IdeaGeneratingProvider] = {}

    def _provider_factory(settings, sf):
        provider_holder["provider"] = IdeaGeneratingProvider(sf)
        return provider_holder["provider"]

    monkeypatch.setattr(cli, "_build_llm_provider", _provider_factory)
    first = runner.invoke(cli.app, ["run", "--profile", "review-line"])
    assert first.exit_code == 0, first.output

    reviewed = runner.invoke(
        cli.app,
        ["review", "--profile", "review-line"],
        input="u\np\n",
    )
    assert reviewed.exit_code == 0, reviewed.output
    assert "Saved: 1 paper decisions, 1 idea decisions" in reviewed.output
    with session_factory() as session:
        paper_feedback = session.execute(select(PaperFeedback)).scalar_one()
        idea_feedback = session.execute(select(IdeaFeedback)).scalar_one()
        assert paper_feedback.status == "useful"
        assert idea_feedback.status == "pursued"

    first_run_query_count = len(adapter.queries)
    adapter.discoverable = [
        _raw(
            "R2",
            "Review Discovery Updated",
            authors=[("Ada Researcher", "A123")],
            topics=["Adaptive Search"],
            venue="Journal of Useful Work",
        )
    ]
    second = runner.invoke(cli.app, ["run", "--profile", "review-line"])
    assert second.exit_code == 0, second.output
    assert len(provider_holder["provider"].calls) == 0
    learned_queries = adapter.queries[first_run_query_count:]
    assert any(query.author_openalex_id == "A123" for query in learned_queries)
    assert any(query.topics == ["Adaptive Search"] for query in learned_queries)
    assert "'feedback_discovery_queries': 2" in second.output
    report_text = _latest_report_text(second.output)
    assert "Review Discovery Updated" not in report_text
    assert "Feedback-guided searches: 2" in report_text


def _latest_report_text(cli_output: str) -> str:
    marker = "'report_path': '"
    start = cli_output.index(marker) + len(marker)
    end = cli_output.index("'", start)
    path = cli_output[start:end]
    from pathlib import Path

    return Path(path).read_text(encoding="utf-8")
