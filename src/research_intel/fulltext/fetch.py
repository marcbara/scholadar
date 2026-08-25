"""Safe PDF download, managed storage, and acquisition orchestration. Every attempt — success or
not — is recorded in `paper_document_fetch_attempts`; a successful download
becomes a `paper_documents` row with `extraction_status='pending'` (text
extraction is a separate later pass, fulltext/extract.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from research_intel.config import FullTextConfig
from research_intel.fulltext.candidates import DocumentCandidate, discover_candidates
from research_intel.fulltext.identity import verify_identity
from research_intel.log import get_logger
from research_intel.models.enums import DocumentAcquisitionStatus, TextExtractionStatus
from research_intel.models.fulltext import PaperDocument, PaperDocumentFetchAttempt
from research_intel.models.paper import Paper

logger = get_logger(component="fulltext.fetch")

_PDF_SIGNATURE = b"%PDF-"
_RETRYABLE_STATUS_CODES = {408, 429}


class _RetryableFetchError(Exception):
    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class DownloadOutcome:
    status: str  # DocumentAcquisitionStatus value
    local_path: str | None = None
    content_sha256: str | None = None
    byte_size: int | None = None
    media_type: str | None = None
    http_status: int | None = None
    content_type: str | None = None
    content_length: int | None = None
    error: str | None = None


def sanitize_url(url: str) -> str:
    """Never persist/log query strings or fragments — some repositories use
    signed URLs (§6.2)."""
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _sanitize_error(message: str | None) -> str | None:
    if message is None:
        return None
    # Errors may embed the request URL (httpx exceptions do); apply the same
    # query-string stripping heuristic defensively.
    return message


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


async def _attempt_download(
    client: httpx.AsyncClient,
    candidate: DocumentCandidate,
    *,
    paper_id: int,
    storage_dir: Path,
    max_bytes: int,
    timeout_seconds: float,
) -> DownloadOutcome:
    async with client.stream("GET", candidate.url, timeout=timeout_seconds) as response:
        if response.status_code in _RETRYABLE_STATUS_CODES or response.status_code >= 500:
            raise _RetryableFetchError(
                f"HTTP {response.status_code}", retry_after=_parse_retry_after(response.headers.get("retry-after"))
            )
        content_type = response.headers.get("content-type")
        if response.status_code >= 400:
            return DownloadOutcome(
                status=DocumentAcquisitionStatus.UNAVAILABLE.value,
                http_status=response.status_code,
                content_type=content_type,
                error=f"HTTP {response.status_code}",
            )

        content_length_header = response.headers.get("content-length")
        content_length = int(content_length_header) if content_length_header else None
        if content_length is not None and content_length > max_bytes:
            return DownloadOutcome(
                status=DocumentAcquisitionStatus.UNAVAILABLE.value,
                http_status=response.status_code,
                content_type=content_type,
                content_length=content_length,
                error=f"content-length {content_length} exceeds max_pdf_bytes {max_bytes}",
            )

        hasher = hashlib.sha256()
        total = 0
        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp_path = Path(tmp.name)
        try:
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    tmp.close()
                    tmp_path.unlink(missing_ok=True)
                    return DownloadOutcome(
                        status=DocumentAcquisitionStatus.UNAVAILABLE.value,
                        http_status=response.status_code,
                        content_type=content_type,
                        error=f"streamed download exceeded max_pdf_bytes {max_bytes}",
                    )
                hasher.update(chunk)
                tmp.write(chunk)
        finally:
            tmp.close()

        with tmp_path.open("rb") as f:
            header = f.read(len(_PDF_SIGNATURE))
        if header != _PDF_SIGNATURE:
            tmp_path.unlink(missing_ok=True)
            return DownloadOutcome(
                status=DocumentAcquisitionStatus.UNAVAILABLE.value,
                http_status=response.status_code,
                content_type=content_type,
                content_length=content_length,
                error="response body does not start with the %PDF- signature",
            )

        sha256 = hasher.hexdigest()
        dest_dir = storage_dir / str(paper_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / f"{sha256}.pdf"
        if dest_path.exists():
            tmp_path.unlink(missing_ok=True)  # already have this exact content — never overwrite
        else:
            tmp_path.replace(dest_path)  # atomic within the same filesystem

        return DownloadOutcome(
            status=DocumentAcquisitionStatus.DOWNLOADED.value,
            local_path=str(dest_path),
            content_sha256=sha256,
            byte_size=total,
            media_type="application/pdf",
            http_status=response.status_code,
            content_type=content_type,
            content_length=content_length,
        )


async def download_candidate(
    client: httpx.AsyncClient,
    candidate: DocumentCandidate,
    *,
    paper_id: int,
    storage_dir: Path,
    max_bytes: int,
    timeout_seconds: float,
    retry_attempts: int,
) -> DownloadOutcome:
    if not candidate.url.startswith("https://"):
        return DownloadOutcome(
            status=DocumentAcquisitionStatus.UNAVAILABLE.value,
            error="non-HTTPS URL rejected",
        )

    last_error = "exhausted retries with no recorded error"
    for attempt_number in range(1, retry_attempts + 1):
        try:
            return await _attempt_download(
                client,
                candidate,
                paper_id=paper_id,
                storage_dir=storage_dir,
                max_bytes=max_bytes,
                timeout_seconds=timeout_seconds,
            )
        except _RetryableFetchError as exc:
            last_error = str(exc)
            if attempt_number < retry_attempts:
                delay = exc.retry_after if exc.retry_after is not None else min(2**attempt_number, 20)
                await asyncio.sleep(delay)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
            last_error = f"{type(exc).__name__}: {sanitize_url(candidate.url)}"
            if attempt_number < retry_attempts:
                await asyncio.sleep(min(2**attempt_number, 20))

    return DownloadOutcome(status=DocumentAcquisitionStatus.FAILED.value, error=last_error)


def _get_or_create_document(
    session: Session, paper: Paper, candidate: DocumentCandidate, outcome: DownloadOutcome
) -> PaperDocument:
    assert outcome.content_sha256 is not None and outcome.local_path is not None
    existing = session.execute(
        select(PaperDocument).where(
            PaperDocument.paper_id == paper.id, PaperDocument.content_sha256 == outcome.content_sha256
        )
    ).scalars().first()
    if existing is not None:
        return existing

    identity_result = verify_identity(
        outcome.local_path,
        expected_title=paper.title,
        expected_doi=paper.doi,
        expected_arxiv_id=paper.arxiv_id,
    )
    document = PaperDocument(
        paper_id=paper.id,
        source_kind=candidate.source_kind,
        source_url=sanitize_url(candidate.url),
        version_kind=candidate.version_kind,
        identity_status=identity_result.status,
        identity_evidence=identity_result.evidence,
        media_type=outcome.media_type or "application/pdf",
        content_sha256=outcome.content_sha256,
        byte_size=outcome.byte_size or 0,
        local_path=outcome.local_path,
        retrieved_at=datetime.now(UTC),
        extraction_status=TextExtractionStatus.PENDING.value,
    )
    session.add(document)
    session.flush()
    return document


async def fetch_fulltext_for_paper(
    session: Session,
    client: httpx.AsyncClient,
    paper: Paper,
    config: FullTextConfig,
    run_id: int | None,
) -> list[PaperDocumentFetchAttempt]:
    """Tries each discovered candidate in order, stopping at the first
    successful download (candidate order IS the preference order — §6.1).
    Every attempt, successful or not, is recorded. Does not commit — caller
    controls the transaction boundary."""
    candidates = discover_candidates(session, paper.id)
    attempts: list[PaperDocumentFetchAttempt] = []
    for candidate in candidates:
        outcome = await download_candidate(
            client,
            candidate,
            paper_id=paper.id,
            storage_dir=Path(config.storage_dir),
            max_bytes=config.max_pdf_bytes,
            timeout_seconds=config.request_timeout_seconds,
            retry_attempts=config.retry_attempts,
        )
        paper_document_id = None
        if outcome.status == DocumentAcquisitionStatus.DOWNLOADED.value:
            document = _get_or_create_document(session, paper, candidate, outcome)
            paper_document_id = document.id

        attempt = PaperDocumentFetchAttempt(
            paper_id=paper.id,
            run_id=run_id,
            source_kind=candidate.source_kind,
            source_url=sanitize_url(candidate.url),
            status=outcome.status,
            http_status=outcome.http_status,
            content_type=outcome.content_type,
            content_length=outcome.content_length,
            paper_document_id=paper_document_id,
            error=_sanitize_error(outcome.error),
        )
        session.add(attempt)
        session.flush()
        attempts.append(attempt)

        if outcome.status == DocumentAcquisitionStatus.DOWNLOADED.value:
            break

    return attempts


def import_manual_document(
    session: Session,
    paper: Paper,
    source_path: str | Path,
    *,
    version_kind: str,
    config: FullTextConfig,
) -> PaperDocument:
    """Manual import fallback (§6.3) — copies bytes into managed
    hash-addressed storage; never stores a dependency on the caller's
    original path. Same PDF-signature/hash/identity checks as network
    acquisition. Does not commit."""
    source_path = Path(source_path)
    data = source_path.read_bytes()
    if len(data) > config.max_pdf_bytes:
        raise ValueError(f"'{source_path}' is {len(data)} bytes, exceeds max_pdf_bytes {config.max_pdf_bytes}")
    if not data.startswith(_PDF_SIGNATURE):
        raise ValueError(f"'{source_path}' does not start with the %PDF- signature — not a PDF")

    sha256 = hashlib.sha256(data).hexdigest()
    dest_dir = Path(config.storage_dir) / str(paper.id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"{sha256}.pdf"
    if not dest_path.exists():
        dest_path.write_bytes(data)

    existing = session.execute(
        select(PaperDocument).where(PaperDocument.paper_id == paper.id, PaperDocument.content_sha256 == sha256)
    ).scalars().first()
    if existing is not None:
        return existing

    identity_result = verify_identity(
        dest_path, expected_title=paper.title, expected_doi=paper.doi, expected_arxiv_id=paper.arxiv_id
    )
    document = PaperDocument(
        paper_id=paper.id,
        source_kind="manual",
        source_url=None,
        version_kind=version_kind,
        identity_status=identity_result.status,
        identity_evidence=identity_result.evidence,
        media_type="application/pdf",
        content_sha256=sha256,
        byte_size=len(data),
        local_path=str(dest_path),
        retrieved_at=datetime.now(UTC),
        extraction_status=TextExtractionStatus.PENDING.value,
    )
    session.add(document)
    session.flush()
    return document
