"""Full-text fetch tests with mocked transport and real temporary storage."""

from __future__ import annotations

from pathlib import Path

import httpx

from research_intel.fulltext.candidates import DocumentCandidate
from research_intel.fulltext.fetch import download_candidate, sanitize_url
from research_intel.models.enums import DocumentAcquisitionStatus

_PDF_BYTES = b"%PDF-1.4\n%some minimal pdf content\n%%EOF"
_CANDIDATE = DocumentCandidate(
    source_kind="arxiv", url="https://arxiv.org/pdf/2301.00001", version_kind="preprint"
)


def test_sanitize_url_strips_query_and_fragment() -> None:
    assert sanitize_url("https://host/path?token=secret&x=1#frag") == "https://host/path"


async def test_successful_download_stores_hash_addressed_file(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(content=_PDF_BYTES, headers={"content-type": "application/pdf"})

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=42, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=1,
        )

    assert outcome.status == DocumentAcquisitionStatus.DOWNLOADED.value
    assert outcome.local_path is not None
    stored = Path(outcome.local_path)
    assert stored.exists()
    assert stored.read_bytes() == _PDF_BYTES
    assert stored.parent.name == "42"
    assert stored.name == f"{outcome.content_sha256}.pdf"


async def test_non_pdf_signature_is_unavailable(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(content=b"<html>not a pdf</html>", headers={"content-type": "text/html"})

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=1, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=1,
        )

    assert outcome.status == DocumentAcquisitionStatus.UNAVAILABLE.value
    assert "signature" in (outcome.error or "")
    assert list(tmp_path.rglob("*.pdf")) == []


async def test_oversized_content_length_is_unavailable_no_download(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(
        content=_PDF_BYTES, headers={"content-type": "application/pdf", "content-length": "10000000"}
    )

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=1, storage_dir=tmp_path, max_bytes=100,
            timeout_seconds=5, retry_attempts=1,
        )

    assert outcome.status == DocumentAcquisitionStatus.UNAVAILABLE.value
    assert list(tmp_path.rglob("*.pdf")) == []


async def test_streamed_oversized_body_without_content_length_header(httpx_mock, tmp_path: Path) -> None:
    big_body = b"%PDF-1.4\n" + b"x" * 500
    httpx_mock.add_response(content=big_body, headers={"content-type": "application/pdf"})

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=1, storage_dir=tmp_path, max_bytes=50,
            timeout_seconds=5, retry_attempts=1,
        )

    assert outcome.status == DocumentAcquisitionStatus.UNAVAILABLE.value
    assert list(tmp_path.rglob("*.pdf")) == []


async def test_permanent_4xx_is_unavailable_not_retried(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(status_code=404)

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=1, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=3,
        )

    assert outcome.status == DocumentAcquisitionStatus.UNAVAILABLE.value
    assert len(httpx_mock.get_requests()) == 1


async def test_429_retries_then_succeeds(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(status_code=429, headers={"retry-after": "0"})
    httpx_mock.add_response(content=_PDF_BYTES, headers={"content-type": "application/pdf"})

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=1, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=3,
        )

    assert outcome.status == DocumentAcquisitionStatus.DOWNLOADED.value
    assert len(httpx_mock.get_requests()) == 2


async def test_5xx_exhausted_retries_is_failed(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(status_code=503)
    httpx_mock.add_response(status_code=503)

    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, _CANDIDATE, paper_id=1, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=2,
        )

    assert outcome.status == DocumentAcquisitionStatus.FAILED.value
    assert len(httpx_mock.get_requests()) == 2


async def test_non_https_url_rejected_without_any_request(tmp_path: Path) -> None:
    candidate = DocumentCandidate(source_kind="openalex_oa", url="http://insecure/pdf", version_kind="unknown")
    async with httpx.AsyncClient() as client:
        outcome = await download_candidate(
            client, candidate, paper_id=1, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=1,
        )
    assert outcome.status == DocumentAcquisitionStatus.UNAVAILABLE.value
    assert "HTTPS" in (outcome.error or "")


async def test_duplicate_content_hash_never_overwrites_existing_file(httpx_mock, tmp_path: Path) -> None:
    httpx_mock.add_response(content=_PDF_BYTES, headers={"content-type": "application/pdf"})
    httpx_mock.add_response(content=_PDF_BYTES, headers={"content-type": "application/pdf"})

    async with httpx.AsyncClient() as client:
        first = await download_candidate(
            client, _CANDIDATE, paper_id=7, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=1,
        )
        stored_path = Path(first.local_path)  # type: ignore[arg-type]
        mtime_before = stored_path.stat().st_mtime_ns

        second = await download_candidate(
            client, _CANDIDATE, paper_id=7, storage_dir=tmp_path, max_bytes=1_000_000,
            timeout_seconds=5, retry_attempts=1,
        )

    assert second.content_sha256 == first.content_sha256
    assert stored_path.stat().st_mtime_ns == mtime_before  # untouched, not rewritten
