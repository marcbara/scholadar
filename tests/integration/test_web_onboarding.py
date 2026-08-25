from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from research_intel.radar.profiles import current_profile_version
from research_intel.resources import resource_text
from research_intel.web.profile_wizard import form_payload, save_profile
from research_intel.web.readiness import inspect_readiness
from research_intel.web.setup_service import upgrade_database
from research_intel.workspace import initialize_workspace

pytestmark = pytest.mark.integration


def _workspace(tmp_path: Path):
    workspace = initialize_workspace(tmp_path / "web-workspace")
    raw = yaml.safe_load(resource_text("templates", "config.example.yaml"))
    raw["database"]["url_env"] = "TEST_DATABASE_URL"
    raw["sources"]["openalex"]["mailto"] = "researcher@example.org"
    workspace.config_file.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return workspace


def test_browser_profile_save_creates_database_version_and_internal_manifest(
    tmp_path: Path, session_factory
) -> None:
    workspace = _workspace(tmp_path)
    definition, references = form_payload(
        {
            "name": "Adaptive Search",
            "description": "Adaptive decision policies for combinatorial search.",
            "research_questions": "When should a solver switch operators?",
            "domains": "combinatorial optimization",
            "methods": "adaptive large neighborhood search",
            "keywords": "adaptive search",
            "adjacent_domains": "automated algorithm design",
            "reference_papers": "10.1000/example\nW123456",
        },
        workspace=workspace,
    )

    saved = save_profile(workspace, definition, references)

    assert saved.version == 1
    assert workspace.profile_path("adaptive-search").is_file()
    manifest_path = workspace.manifests_dir / "adaptive-search-references.yaml"
    assert manifest_path.is_file()
    assert "https://doi.org/10.1000/example" in manifest_path.read_text(encoding="utf-8")
    with session_factory() as session:
        profile, version = current_profile_version(session, "adaptive-search")
        assert profile.name == "Adaptive Search"
        assert version.adjacent_domains == ["automated algorithm design"]


def test_web_migration_service_and_readiness_use_real_postgresql(tmp_path: Path, engine) -> None:
    database_url = os.environ["TEST_DATABASE_URL"]
    workspace = _workspace(tmp_path)
    raw = yaml.safe_load(workspace.config_file.read_text(encoding="utf-8"))
    raw["database"]["url_env"] = "DATABASE_URL"
    workspace.config_file.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    workspace.env_file.write_text(
        f"DATABASE_URL={database_url}\nANTHROPIC_API_KEY=test-only-key\n", encoding="utf-8"
    )

    upgrade_database(database_url)
    readiness = inspect_readiness(workspace)

    assert readiness.database is True
    assert readiness.migrations is True
    assert readiness.ready is True
