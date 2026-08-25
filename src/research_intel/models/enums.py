"""Status vocabularies, defined once and reused by SQL CHECK constraints
(via migrations), ORM models, and CLI output — see CLAUDE.md conventions.
"""

from __future__ import annotations

import enum


class IngestionStatus(enum.StrEnum):
    INGESTED = "ingested"
    NORMALIZED = "normalized"
    ANALYZED = "analyzed"
    FAILED = "failed"


class NormalizationStatus(enum.StrEnum):
    PENDING = "pending"
    NORMALIZED = "normalized"
    FAILED = "failed"


class DuplicateCandidateStatus(enum.StrEnum):
    OPEN = "open"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class RunStatus(enum.StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


class RunKind(enum.StrEnum):
    BACKFILL = "backfill"
    INGEST = "ingest"
    DAILY = "daily"
    ANALYZE = "analyze"
    RADAR = "radar"
    IDEAS = "ideas"


class LLMCallStatus(enum.StrEnum):
    OK = "ok"
    SCHEMA_INVALID = "schema_invalid"
    REPAIRED = "repaired"
    FAILED = "failed"
    CACHE_HIT = "cache_hit"


class Confidence(enum.StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class DocumentAcquisitionStatus(enum.StrEnum):
    """Acquisition lifecycle recorded in paper_document_fetch_attempts."""

    PENDING = "pending"
    DOWNLOADED = "downloaded"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    IDENTITY_UNVERIFIED = "identity_unverified"


class TextExtractionStatus(enum.StrEnum):
    PENDING = "pending"
    EXTRACTED = "extracted"
    FAILED = "failed"
    INSUFFICIENT_TEXT = "insufficient_text"
    DOCUMENT_TOO_LARGE = "document_too_large"


class DocumentSourceKind(enum.StrEnum):
    ARXIV = "arxiv"
    OPENALEX_OA = "openalex_oa"
    MANUAL = "manual"


class DocumentVersionKind(enum.StrEnum):
    PUBLISHED = "published"
    ACCEPTED_MANUSCRIPT = "accepted_manuscript"
    PREPRINT = "preprint"
    UNKNOWN = "unknown"


class DocumentIdentityStatus(enum.StrEnum):
    VERIFIED = "verified"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class DigestStatus(enum.StrEnum):
    READY = "ready"
    PARTIAL = "partial"
    INSUFFICIENT_INPUT = "insufficient_input"


class DigestScope(enum.StrEnum):
    METADATA_ABSTRACT = "metadata_abstract"
    FULL_TEXT = "full_text"


class ProfileRelevance(enum.StrEnum):
    DIRECT = "direct"
    ADJACENT = "adjacent"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"


class RecommendedAction(enum.StrEnum):
    IGNORE = "ignore"
    WATCH = "watch"
    READ = "read"
    USE = "use"
    INVESTIGATE_NOW = "investigate_now"


class PaperFeedbackStatus(enum.StrEnum):
    SEEN = "seen"
    WORTH_READING = "worth_reading"
    USEFUL = "useful"
    IRRELEVANT = "irrelevant"


class IdeaFeedbackStatus(enum.StrEnum):
    PURSUED = "pursued"
    PARKED = "parked"
    DISMISSED = "dismissed"


class ImpactType(enum.StrEnum):
    METHOD = "method"
    PROBLEM = "problem"
    EVIDENCE = "evidence"
    CAPABILITY = "capability"
    THREAT = "threat"
    OPPORTUNITY = "opportunity"
    CONTEXT = "context"


class FindingKind(enum.StrEnum):
    PROBLEM = "problem"
    APPROACH = "approach"
    MECHANISM = "mechanism"
    CLAIM = "claim"
    METHOD_OBJECT = "method_object"
    APPLICATION = "application"
    UNCERTAINTY = "uncertainty"
    IDEA_HOOK = "idea_hook"


class IdeaSeedStatus(enum.StrEnum):
    PROPOSED = "proposed"
    WATCH = "watch"
    PURSUE = "pursue"
    DISMISSED = "dismissed"


class IdeaSourceRole(enum.StrEnum):
    PROBLEM = "problem"
    METHOD = "method"
    EVIDENCE = "evidence"
    INSPIRATION = "inspiration"
    TENSION = "tension"


class AnchorRole(enum.StrEnum):
    FOUNDATIONAL = "foundational"
    CURRENT_WORK = "current_work"
    POSITIVE_EXAMPLE = "positive_example"
    NEGATIVE_EXAMPLE = "negative_example"
