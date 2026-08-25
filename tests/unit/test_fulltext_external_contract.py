"""Live full-text acquisition contract tests. Excluded from the default run; use
`pytest -m external`. Hits the real network. No API key required. Validates
contract SHAPE only (a real PDF comes back, a real OA location resolves) —
not analysis correctness."""

from __future__ import annotations

import httpx
import pytest

from research_intel.fulltext.candidates import DocumentCandidate
from research_intel.fulltext.fetch import download_candidate

pytestmark = pytest.mark.external

# "Attention Is All You Need" — a long-stable, always-available arXiv paper.
_STABLE_ARXIV_ID = "1706.03762"


async def test_stable_arxiv_pdf_downloads_and_is_a_real_pdf(tmp_path) -> None:
    candidate = DocumentCandidate(
        source_kind="arxiv", url=f"https://arxiv.org/pdf/{_STABLE_ARXIV_ID}", version_kind="preprint"
    )
    headers = {"User-Agent": "scholadar/0.1 (contract test)"}
    async with httpx.AsyncClient(headers=headers) as client:
        outcome = await download_candidate(
            client, candidate, paper_id=999999, storage_dir=tmp_path, max_bytes=52_428_800,
            timeout_seconds=45, retry_attempts=3,
        )

    assert outcome.status == "downloaded"
    assert outcome.local_path is not None
    assert outcome.byte_size is not None and outcome.byte_size > 1000
    with open(outcome.local_path, "rb") as f:
        assert f.read(5) == b"%PDF-"


_STABLE_OPENALEX_WORK_ID = "W2626778328"  # "Attention Is All You Need" — has a stable OA pdf_url


async def test_openalex_work_exposes_a_fetchable_oa_pdf_location(tmp_path) -> None:
    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"https://api.openalex.org/works/{_STABLE_OPENALEX_WORK_ID}",
            params={"mailto": "test@example.com"},
            timeout=30,
        )
        response.raise_for_status()
        work = response.json()
        pdf_url = (work.get("best_oa_location") or {}).get("pdf_url")
        assert pdf_url, "expected best_oa_location.pdf_url on a known-OA work"

        candidate = DocumentCandidate(source_kind="openalex_oa", url=pdf_url, version_kind="preprint")
        outcome = await download_candidate(
            client, candidate, paper_id=999998, storage_dir=tmp_path, max_bytes=52_428_800,
            timeout_seconds=45, retry_attempts=3,
        )
    assert outcome.status in ("downloaded", "unavailable")  # contract shape only, not guaranteed reachable
