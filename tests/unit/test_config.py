from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from research_intel.config import load_settings

VALID_CONFIG = {
    "system": {"timezone": "Europe/Madrid", "master_seed": 1},
    "database": {"url_env": "TEST_DATABASE_URL"},
    "sources": {
        "openalex": {"enabled": True, "mailto": "a@b.com"},
        "arxiv": {"enabled": False},
        "crossref": {"enabled": False},
        "openreview": {"enabled": False},
    },
    "models": {
        "cheap": {"provider": "anthropic", "model": "haiku"},
        "strong": {"provider": "anthropic", "model": "sonnet"},
    },
    "pricing": {"anthropic": {"haiku": {"input": 0.5, "output": 1.5}, "sonnet": {"input": 3, "output": 15}}},
    "limits": {
        "max_daily_llm_cost_eur": 5,
        "max_monthly_llm_cost_eur": 100,
        "max_frontier_calls_per_day": 10,
    },
    "output": {"base_dir": "output"},
}


def _write_config(tmp_path: Path, overrides: dict) -> Path:
    import copy

    config = copy.deepcopy(VALID_CONFIG)
    config.update(overrides)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.dump(config), encoding="utf-8")
    return path


def test_valid_config_loads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    path = _write_config(tmp_path, {})
    settings = load_settings(path)
    assert settings.system.master_seed == 1
    assert settings.database.resolve_url() == "postgresql://x"


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(tmp_path / "does_not_exist.yaml")


def test_openalex_enabled_without_mailto_fails(tmp_path: Path) -> None:
    import copy

    config = copy.deepcopy(VALID_CONFIG)
    config["sources"]["openalex"] = {"enabled": True}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.dump(config), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_settings(path)


def test_zero_price_for_enabled_paid_model_fails(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        {"pricing": {"anthropic": {"haiku": {"input": 0, "output": 0}, "sonnet": {"input": 3, "output": 15}}}},
    )
    with pytest.raises(ValidationError):
        load_settings(path)


def test_missing_price_entry_for_enabled_model_fails(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path, {"pricing": {"anthropic": {"sonnet": {"input": 3, "output": 15}}}}
    )
    with pytest.raises(ValidationError):
        load_settings(path)


def test_unknown_top_level_key_rejected(tmp_path: Path) -> None:
    path = _write_config(tmp_path, {"unexpected_key": "value"})
    with pytest.raises(ValidationError):
        load_settings(path)


def test_free_model_kind_allows_zero_price(tmp_path: Path) -> None:
    import copy

    config = copy.deepcopy(VALID_CONFIG)
    config["models"]["cheap"]["kind"] = "mock"
    config["pricing"]["anthropic"]["haiku"] = {"input": 0, "output": 0}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.dump(config), encoding="utf-8")
    settings = load_settings(path)
    assert settings.models.cheap.kind == "mock"


def test_unresolved_database_env_var_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOME_UNSET_VAR", raising=False)
    config_overrides = {"database": {"url_env": "SOME_UNSET_VAR"}}
    path = _write_config(tmp_path, config_overrides)
    settings = load_settings(path)
    with pytest.raises(ValueError):
        settings.database.resolve_url()


def test_full_text_config_defaults_when_omitted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    path = _write_config(tmp_path, {})
    settings = load_settings(path)
    assert settings.full_text.storage_dir == "data/fulltext"
    assert settings.full_text.preferred_version_order == [
        "published",
        "accepted_manuscript",
        "preprint",
        "unknown",
    ]
    assert settings.radar.default_max_papers == 50
    assert settings.radar.discovery_max_feedback_queries_per_source == 2


def test_non_positive_radar_limit_is_rejected(tmp_path: Path) -> None:
    path = _write_config(tmp_path, {"radar": {"default_max_papers": 0}})
    with pytest.raises(ValidationError):
        load_settings(path)


def test_feedback_discovery_can_be_disabled_but_not_negative(tmp_path: Path) -> None:
    disabled = _write_config(
        tmp_path, {"radar": {"discovery_max_feedback_queries_per_source": 0}}
    )
    assert load_settings(disabled).radar.discovery_max_feedback_queries_per_source == 0

    negative = _write_config(
        tmp_path, {"radar": {"discovery_max_feedback_queries_per_source": -1}}
    )
    with pytest.raises(ValidationError):
        load_settings(negative)


def test_full_text_negative_timeout_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    path = _write_config(tmp_path, {"full_text": {"request_timeout_seconds": -1}})
    with pytest.raises(ValidationError):
        load_settings(path)


def test_full_text_fraction_out_of_range_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    path = _write_config(tmp_path, {"full_text": {"min_nonempty_page_fraction": 1.5}})
    with pytest.raises(ValidationError):
        load_settings(path)


def test_full_text_zero_max_pdf_bytes_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    path = _write_config(tmp_path, {"full_text": {"max_pdf_bytes": 0}})
    with pytest.raises(ValidationError):
        load_settings(path)


def test_full_text_storage_dir_root_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    root = Path(tmp_path.anchor)
    path = _write_config(tmp_path, {"full_text": {"storage_dir": str(root)}})
    with pytest.raises(ValidationError):
        load_settings(path)


def test_full_text_unknown_preferred_version_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    path = _write_config(tmp_path, {"full_text": {"preferred_version_order": ["published", "bogus"]}})
    with pytest.raises(ValidationError):
        load_settings(path)
