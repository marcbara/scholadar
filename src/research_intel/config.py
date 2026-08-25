"""Configuration loading and validation.

Config values (model IDs, prices, limits, domains) live in config/config.yaml,
never hardcoded in source. Validation rejects unknown keys, missing required
fields for enabled sources, and zero/missing prices for enabled paid models.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SystemConfig(StrictModel):
    timezone: str
    master_seed: int


class DatabaseConfig(StrictModel):
    url_env: str

    def resolve_url(self) -> str:
        url = os.environ.get(self.url_env)
        if not url:
            raise ValueError(
                f"database.url_env references '{self.url_env}', but that "
                "environment variable is not set"
            )
        return url


class OpenAlexSourceConfig(StrictModel):
    enabled: bool
    mailto: str | None = None

    @model_validator(mode="after")
    def _mailto_required_if_enabled(self) -> OpenAlexSourceConfig:
        if self.enabled and not self.mailto:
            raise ValueError("sources.openalex.mailto is required when openalex is enabled")
        return self


class SimpleSourceConfig(StrictModel):
    enabled: bool


class SourcesConfig(StrictModel):
    openalex: OpenAlexSourceConfig
    arxiv: SimpleSourceConfig
    crossref: SimpleSourceConfig
    openreview: SimpleSourceConfig


class ModelSpec(StrictModel):
    provider: str
    model: str
    kind: Literal["paid", "local", "mock", "free"] = "paid"


class ModelsConfig(StrictModel):
    cheap: ModelSpec
    strong: ModelSpec


class PriceEntry(StrictModel):
    input: float
    output: float


class PricingConfig(StrictModel):
    anthropic: dict[str, PriceEntry] = Field(default_factory=dict)
    openai: dict[str, PriceEntry] = Field(default_factory=dict)


class LimitsConfig(StrictModel):
    max_daily_llm_cost_eur: float
    max_monthly_llm_cost_eur: float
    max_frontier_calls_per_day: int


class OutputConfig(StrictModel):
    base_dir: str


class RadarConfig(StrictModel):
    digest_max_tokens: int = 1800
    impact_max_tokens: int = 1800
    ideas_max_tokens: int = 5000
    max_findings_for_ideas: int = 40
    default_max_papers: int = 50
    # `run` command discovery bounds (BACKLOG.md P0 "Incremental discovery"):
    # a small deterministic set of one-term queries per enabled source,
    # sharing one source-level result cap, with a bounded initial lookback.
    discovery_max_queries_per_source: int = 5
    # Extra bounded probes learned from explicit useful/worth-reading feedback.
    # Zero disables feedback-driven expansion without discarding saved reviews.
    discovery_max_feedback_queries_per_source: int = 2
    discovery_max_results_per_source: int = 25
    discovery_initial_lookback_days: int = 60

    @model_validator(mode="after")
    def _positive_limits(self) -> RadarConfig:
        values = (
            self.digest_max_tokens,
            self.impact_max_tokens,
            self.ideas_max_tokens,
            self.max_findings_for_ideas,
            self.default_max_papers,
            self.discovery_max_queries_per_source,
            self.discovery_max_results_per_source,
            self.discovery_initial_lookback_days,
        )
        if any(value <= 0 for value in values):
            raise ValueError("all radar limits must be positive")
        if self.discovery_max_feedback_queries_per_source < 0:
            raise ValueError("discovery_max_feedback_queries_per_source cannot be negative")
        return self


class FullTextConfig(StrictModel):
    """Optional acquisition/extraction thresholds."""

    storage_dir: str = "data/fulltext"
    request_timeout_seconds: float = 45
    max_pdf_bytes: int = 52_428_800
    max_analysis_characters: int = 600_000
    min_total_extracted_characters: int = 3_000
    min_nonempty_page_fraction: float = 0.60
    retry_attempts: int = 3
    user_agent: str = "scholadar/0.1"
    preferred_version_order: list[str] = Field(
        default_factory=lambda: ["published", "accepted_manuscript", "preprint", "unknown"]
    )

    @model_validator(mode="after")
    def _validate_thresholds(self) -> FullTextConfig:
        if self.request_timeout_seconds <= 0:
            raise ValueError("full_text.request_timeout_seconds must be positive")
        if self.max_pdf_bytes <= 0:
            raise ValueError("full_text.max_pdf_bytes must be positive")
        if self.max_analysis_characters <= 0:
            raise ValueError("full_text.max_analysis_characters must be positive")
        if self.min_total_extracted_characters <= 0:
            raise ValueError("full_text.min_total_extracted_characters must be positive")
        if not 0 <= self.min_nonempty_page_fraction <= 1:
            raise ValueError("full_text.min_nonempty_page_fraction must be in [0, 1]")
        if self.retry_attempts <= 0:
            raise ValueError("full_text.retry_attempts must be positive")
        storage_path = Path(self.storage_dir)
        if storage_path.is_absolute() and (
            storage_path == Path(storage_path.anchor) or storage_path == Path.home()
        ):
            raise ValueError(
                f"full_text.storage_dir '{self.storage_dir}' must not be a filesystem root or home "
                "directory — that would scatter downloaded PDFs across an unrelated location"
            )
        invalid = set(self.preferred_version_order) - {
            "published",
            "accepted_manuscript",
            "preprint",
            "unknown",
        }
        if invalid:
            raise ValueError(f"full_text.preferred_version_order has unknown value(s): {sorted(invalid)}")
        return self


class Settings(StrictModel):
    system: SystemConfig
    database: DatabaseConfig
    sources: SourcesConfig
    models: ModelsConfig
    pricing: PricingConfig
    limits: LimitsConfig
    output: OutputConfig
    radar: RadarConfig = Field(default_factory=RadarConfig)
    full_text: FullTextConfig = Field(default_factory=FullTextConfig)

    @model_validator(mode="after")
    def _enabled_paid_models_have_nonzero_price(self) -> Settings:
        for field_name in ("cheap", "strong"):
            spec: ModelSpec | None = getattr(self.models, field_name)
            if spec is None or spec.kind != "paid":
                continue
            price_table = getattr(self.pricing, spec.provider, None)
            if price_table is None:
                raise ValueError(
                    f"models.{field_name} uses provider '{spec.provider}', which has "
                    "no pricing table under `pricing:`"
                )
            entry = price_table.get(spec.model)
            if entry is None:
                raise ValueError(
                    f"models.{field_name} references model '{spec.model}', which has "
                    f"no entry under pricing.{spec.provider}"
                )
            if entry.input <= 0 or entry.output <= 0:
                raise ValueError(
                    f"pricing.{spec.provider}.{spec.model} has a zero/non-positive "
                    f"price, but models.{field_name} is kind='paid'. Set kind to "
                    "'local'/'mock'/'free' if this model is genuinely free."
                )
        return self


def load_settings(config_path: str | Path) -> Settings:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(
            f"Config file not found: {path}. Copy config/config.example.yaml to "
            "config/config.yaml and fill in CONFIGURE_ME values."
        )
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Settings.model_validate(raw)


def resolve_workspace_paths(settings: Settings, workspace_root: str | Path) -> Settings:
    """Resolve runtime storage paths relative to a workspace, not process CWD."""
    root = Path(workspace_root).resolve()
    output = Path(settings.output.base_dir).expanduser()
    storage = Path(settings.full_text.storage_dir).expanduser()
    if not output.is_absolute():
        output = root / output
    if not storage.is_absolute():
        storage = root / storage
    return settings.model_copy(
        update={
            "output": settings.output.model_copy(update={"base_dir": str(output.resolve())}),
            "full_text": settings.full_text.model_copy(update={"storage_dir": str(storage.resolve())}),
        }
    )
