from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from research_intel.resources import resource_text
from research_intel.web import app as web_app
from research_intel.web.app import create_app
from research_intel.web.profile_wizard import form_payload, parse_reference_lines, slugify
from research_intel.web.readiness import Readiness
from research_intel.web.setup_service import SetupInput, apply_setup, scaffold_workspace
from research_intel.workspace import initialize_workspace


def _ready(*, profile_count: int = 0) -> Readiness:
    return Readiness(True, True, True, True, True, True, profile_count)


def test_demo_loads_without_database_or_api_key(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "demo")
    client = TestClient(create_app(workspace, demo=True))

    response = client.get("/")

    assert response.status_code == 200
    assert "Read-only demo" in response.text
    assert "no network" in response.text
    assert "Scholadar" in response.text


def test_static_assets_are_packaged(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "demo")
    client = TestClient(create_app(workspace, demo=True))

    css = client.get("/static/app.css")
    javascript = client.get("/static/app.js")

    assert css.status_code == 200
    assert "--paper" in css.text
    assert "onboarding-shell" in css.text
    assert javascript.status_code == 200
    assert "api/runs" in javascript.text
    assert "data-example-profile" in javascript.text


def test_unconfigured_root_redirects_to_onboarding_without_database(tmp_path: Path) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "new"))
    client = TestClient(create_app(workspace))

    response = client.get("/", follow_redirects=False)
    onboarding = client.get("/onboarding")

    assert response.status_code == 307
    assert response.headers["location"] == "/onboarding"
    assert onboarding.status_code == 200
    assert "Make the radar yours" in onboarding.text
    assert "makes no OpenAlex, arXiv or model call" in onboarding.text


def test_configured_navigation_says_settings_not_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "configured"))
    monkeypatch.setattr(web_app, "inspect_readiness", lambda *args, **kwargs: _ready())
    client = TestClient(create_app(workspace))

    response = client.get("/settings")

    assert response.status_code == 200
    assert '>Settings</a>' in response.text
    assert '>Setup</a>' not in response.text
    assert "Your radar is already configured" in response.text


def test_settings_never_returns_existing_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "settings"))
    workspace.env_file.write_text(
        "DATABASE_URL=postgresql://secret-db\nANTHROPIC_API_KEY=secret-key\n", encoding="utf-8"
    )
    monkeypatch.setattr(web_app, "inspect_readiness", lambda *args, **kwargs: _ready())
    client = TestClient(create_app(workspace))

    response = client.get("/settings")

    assert response.status_code == 200
    assert "secret-db" not in response.text
    assert "secret-key" not in response.text
    assert "Saved — leave blank to keep" in response.text


def test_invalid_database_does_not_persist_submitted_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "safe-setup"))
    before_config = workspace.config_file.read_text(encoding="utf-8")
    before_env = workspace.env_file.read_text(encoding="utf-8")

    def fail(_url: str, *, attempts: int = 1) -> None:
        raise RuntimeError("unreachable test database")

    monkeypatch.setattr("research_intel.web.setup_service.verify_database", fail)
    setup = SetupInput(
        database_mode="existing",
        database_url="postgresql+psycopg://bad.invalid/database",
        anthropic_api_key="submitted-secret",
        mailto="researcher@example.org",
        timezone="Europe/Madrid",
        daily_budget=5,
        monthly_budget=100,
        frontier_calls=10,
    )

    with pytest.raises(RuntimeError, match="unreachable"):
        apply_setup(workspace, setup)

    assert workspace.config_file.read_text(encoding="utf-8") == before_config
    assert workspace.env_file.read_text(encoding="utf-8") == before_env


def test_settings_post_uses_write_only_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "save"))
    captured: list[SetupInput] = []
    monkeypatch.setattr(web_app, "inspect_readiness", lambda *args, **kwargs: _ready())
    monkeypatch.setattr(web_app, "apply_setup", lambda workspace, setup: captured.append(setup))
    client = TestClient(create_app(workspace))

    response = client.post(
        "/settings",
        data={
            "database_url": "",
            "anthropic_api_key": "",
            "timezone": "Europe/Madrid",
            "mailto": "researcher@example.org",
            "openalex_enabled": "on",
            "arxiv_enabled": "on",
            "cheap_model": "cheap-model",
            "cheap_input_price": "1",
            "cheap_output_price": "2",
            "strong_model": "strong-model",
            "strong_input_price": "3",
            "strong_output_price": "4",
            "daily_budget": "5",
            "monthly_budget": "100",
            "frontier_calls": "10",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert captured[0].mailto == "researcher@example.org"
    assert captured[0].anthropic_api_key == ""


def test_profile_wizard_has_examples_and_no_manifest_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "profile-ui"))
    monkeypatch.setattr(web_app, "inspect_readiness", lambda *args, **kwargs: _ready())
    client = TestClient(create_app(workspace))

    response = client.get("/profile/new")

    assert response.status_code == 200
    assert "Load a generic operations-research example" in response.text
    assert "DOI, OpenAlex" in response.text
    assert "reference_manifest" not in response.text
    assert "Slug" not in response.text


def test_profile_form_auto_slug_and_preserves_advanced_fields(tmp_path: Path) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "profile-parse"))
    definition, references = form_payload(
        {
            "name": "Óptimización Dinámica & IA",
            "description": "A concrete research direction.",
            "research_questions": "Can policies adapt online?",
            "domains": "operations research",
            "methods": "reinforcement learning",
            "keywords": "adaptive optimization",
            "adjacent_domains": "robotics",
            "exclusions": "descriptive-only work",
            "practical_constraints": "open benchmarks",
            "reference_papers": "10.1000/Example\nW123456\n2407.01234v2",
        },
        workspace=workspace,
    )

    assert slugify("Óptimización Dinámica & IA") == "optimizacion-dinamica-ia"
    assert definition.slug == "optimizacion-dinamica-ia"
    assert definition.adjacent_domains == ["robotics"]
    assert definition.exclusions == ["descriptive-only work"]
    assert definition.practical_constraints == ["open benchmarks"]
    assert len(references) == 3
    assert references[0].sources[0].id == "https://doi.org/10.1000/example"
    assert references[2].sources[0].id == "2407.01234"


def test_reference_parser_rejects_ambiguous_free_text() -> None:
    with pytest.raises(ValueError, match="Could not recognize"):
        parse_reference_lines("A paper title, probably from 2024")


def test_new_profile_cannot_silently_overwrite_same_generated_slug(tmp_path: Path) -> None:
    workspace = scaffold_workspace(initialize_workspace(tmp_path / "collision"))
    workspace.profile_path("adaptive-search").write_text(
        "slug: adaptive-search\nname: Adaptive Search\ndescription: Existing line.\n"
        "domains: [optimization]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="already exists"):
        form_payload(
            {
                "name": "Adaptive Search",
                "description": "Different content.",
                "domains": "search",
            },
            workspace=workspace,
        )


def test_packaged_default_configuration_is_valid(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "defaults")
    workspace.config_file.write_text(
        resource_text("templates", "config.example.yaml"), encoding="utf-8"
    )
    assert "CONFIGURE_ME, output" not in workspace.config_file.read_text(encoding="utf-8")
