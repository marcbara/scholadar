"""Ingest pipeline with a three-transaction failure protocol.

    TX1: insert staging row as 'pending'                          -> commit
    TX2: normalize + canonical upsert + relationships
         + mark record 'normalized' + append attempt row          -> commit
         on error                                                 -> rollback (staging stays 'pending')
    TX3: on TX2 error: mark record 'failed' + latest error,
         append failed attempt row, mark run 'incomplete'         -> commit

Idempotent: re-ingesting the same (source, native_id, hash) is a no-op.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from research_intel.ingest.deduplicate import find_and_record_fuzzy_candidates
from research_intel.ingest.normalize import upsert_canonical_paper
from research_intel.log import get_logger
from research_intel.models.enums import NormalizationStatus, RunStatus
from research_intel.models.paper import NormalizationAttempt, SourceRecord
from research_intel.models.run import Run
from research_intel.sources.base import AdapterRegistry, RawRecord, SourceAdapter, resolve_adapter

logger = get_logger(component="ingest.pipeline")


@dataclass(frozen=True)
class IngestOutcome:
    source_record_id: int
    status: str  # 'staged_only' | 'normalized' | 'failed'
    paper_id: int | None = None
    error: str | None = None


def _stage_record(session: Session, raw: RawRecord) -> SourceRecord | None:
    """TX1. Returns the staging row, or None if this exact revision was
    already staged (idempotent re-ingest)."""
    existing = session.execute(
        select(SourceRecord).where(
            SourceRecord.source == raw.source,
            SourceRecord.source_native_id == raw.source_native_id,
            SourceRecord.metadata_hash == raw.metadata_hash,
        )
    ).scalars().first()
    if existing is not None:
        return None

    record = SourceRecord(
        source=raw.source,
        source_native_id=raw.source_native_id,
        retrieved_at=raw.retrieved_at,
        raw_metadata=raw.payload,
        metadata_hash=raw.metadata_hash,
        schema_version=raw.schema_version,
        normalization_status=NormalizationStatus.PENDING.value,
    )
    session.add(record)
    session.flush()
    return record


def ingest_record(
    session_factory: sessionmaker[Session],
    adapter: SourceAdapter,
    raw: RawRecord,
    run_id: int | None,
    adapters: AdapterRegistry | None = None,
) -> IngestOutcome:
    """`adapter` normalizes THIS record. `adapters` is the full
    AdapterRegistry used to resolve other sources when
    reconciling a paper merged across sources — defaults to `{adapter.name:
    adapter}` for the common single-adapter case, so every existing
    single-source call site keeps working unchanged. Pass an explicit
    multi-entry registry when ingesting from more than one source type."""
    # TX1. An already-normalized exact revision is the idempotent no-op.
    # Pending/failed exact revisions are different: the raw payload is
    # already durable, but normalization still needs to be attempted again
    # (for example after deploying a normalizer fix).
    retry_existing = False
    with session_factory() as tx1:
        record = _stage_record(tx1, raw)
        tx1.commit()
        if record is None:
            log = logger.bind(
                run_id=run_id, stage="ingest", source=raw.source, source_native_id=raw.source_native_id
            )
            log.info("ingest.already_staged")
            existing = tx1.execute(
                select(SourceRecord).where(
                    SourceRecord.source == raw.source,
                    SourceRecord.source_native_id == raw.source_native_id,
                    SourceRecord.metadata_hash == raw.metadata_hash,
                )
            ).scalars().first()
            assert existing is not None
            source_record_id = existing.id
            retry_existing = existing.normalization_status in {
                NormalizationStatus.PENDING.value,
                NormalizationStatus.FAILED.value,
            }
            if not retry_existing:
                return IngestOutcome(source_record_id=existing.id, status="staged_only")
        else:
            source_record_id = record.id

    if retry_existing:
        logger.bind(
            run_id=run_id,
            stage="ingest",
            source=raw.source,
            source_native_id=raw.source_native_id,
            source_record_id=source_record_id,
        ).info("ingest.retrying_staged")

    return _attempt_normalization(session_factory, adapter, source_record_id, run_id, adapters)


def _attempt_normalization(
    session_factory: sessionmaker[Session],
    adapter: SourceAdapter,
    source_record_id: int,
    run_id: int | None,
    adapters: AdapterRegistry | None = None,
) -> IngestOutcome:
    """TX2 (+ TX3 on failure). Shared by ingest_record (fresh staging) and
    retry_failed_records (existing staged/failed record) — retrying must NOT
    go through _stage_record's idempotent-hash check, which would treat an
    already-staged failed record as 'nothing to do' and skip normalization."""
    registry: AdapterRegistry = adapters if adapters is not None else {adapter.name: adapter}
    # TX2
    try:
        with session_factory() as tx2:
            record = tx2.get(SourceRecord, source_record_id)
            assert record is not None
            raw_for_normalize = RawRecord(
                source=record.source,
                source_native_id=record.source_native_id,
                retrieved_at=record.retrieved_at,
                payload=record.raw_metadata,
                metadata_hash=record.metadata_hash,
                schema_version=record.schema_version,
            )
            record_adapter = resolve_adapter(registry, record.source)
            normalized = record_adapter.normalize(raw_for_normalize)
            paper = upsert_canonical_paper(
                session=tx2,
                adapters=registry,
                source=record.source,
                source_native_id=record.source_native_id,
                latest_record_id=record.id,
                source_url=normalized.source_url,
                normalized=normalized,
            )
            tx2.flush()
            find_and_record_fuzzy_candidates(tx2, paper)

            record.paper_id = paper.id
            record.normalization_status = NormalizationStatus.NORMALIZED.value
            record.normalization_error = None
            record.updated_at = datetime.now(UTC)
            tx2.add(
                NormalizationAttempt(
                    source_record_id=record.id,
                    run_id=run_id,
                    status="normalized",
                )
            )
            tx2.commit()
            logger.bind(
                run_id=run_id, stage="ingest", source=record.source, paper_id=paper.id
            ).info("ingest.normalized")
            return IngestOutcome(
                source_record_id=source_record_id, status="normalized", paper_id=paper.id
            )
    except Exception as exc:  # noqa: BLE001 — deliberately broad: any TX2 failure routes to TX3
        error_message = f"{type(exc).__name__}: {exc}"
        logger.bind(
            run_id=run_id, stage="ingest", source_record_id=source_record_id, error=error_message
        ).warning("ingest.normalization_failed")

        # TX3 — separate transaction; must not live inside the failed TX2.
        with session_factory() as tx3:
            record = tx3.get(SourceRecord, source_record_id)
            assert record is not None
            record.normalization_status = NormalizationStatus.FAILED.value
            record.normalization_error = error_message
            record.updated_at = datetime.now(UTC)
            tx3.add(
                NormalizationAttempt(
                    source_record_id=record.id,
                    run_id=run_id,
                    status="failed",
                    error=error_message,
                )
            )
            if run_id is not None:
                run = tx3.get(Run, run_id)
                if run is not None and run.status == RunStatus.RUNNING.value:
                    run.status = RunStatus.INCOMPLETE.value
            tx3.commit()

        return IngestOutcome(
            source_record_id=source_record_id, status="failed", error=error_message
        )


def retry_failed_records(
    session_factory: sessionmaker[Session],
    adapter: SourceAdapter,
    run_id: int | None,
    adapters: AdapterRegistry | None = None,
) -> list[IngestOutcome]:
    """Re-attempt normalization for every source_record currently in 'failed'
    status for this adapter's source, re-reading the stored payload (never
    re-fetching from the network). Goes straight to TX2/TX3 on the existing
    staged record — does NOT go through ingest_record's TX1, whose
    idempotent-hash check would see the already-staged row and skip
    normalization entirely. See `ingest_record` for the `adapters` param."""
    with session_factory() as session:
        failed_ids = session.execute(
            select(SourceRecord.id).where(
                SourceRecord.source == adapter.name,
                SourceRecord.normalization_status == NormalizationStatus.FAILED.value,
            )
        ).scalars().all()

    return [
        _attempt_normalization(session_factory, adapter, record_id, run_id, adapters)
        for record_id in failed_ids
    ]
