from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from research_intel.resources import resource_text
from research_intel.web.app import create_app
from research_intel.workspace import initialize_workspace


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
    assert javascript.status_code == 200
    assert "api/runs" in javascript.text


def test_setup_never_returns_existing_secrets(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "setup")
    workspace.config_file.write_text(
        resource_text("templates", "config.example.yaml"), encoding="utf-8"
    )
    workspace.env_file.write_text(
        "DATABASE_URL=postgresql://secret-db\nANTHROPIC_API_KEY=secret-key\n", encoding="utf-8"
    )
    client = TestClient(create_app(workspace, demo=True))

    response = client.get("/setup")

    assert response.status_code == 200
    assert "secret-db" not in response.text
    assert "secret-key" not in response.text


def test_setup_validates_and_saves_operational_config(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "setup-save")
    workspace.config_file.write_text(
        resource_text("templates", "config.example.yaml"), encoding="utf-8"
    )
    workspace.env_file.write_text("DATABASE_URL=old\nANTHROPIC_API_KEY=old\n", encoding="utf-8")
    client = TestClient(create_app(workspace, demo=True))

    response = client.post(
        "/setup",
        data={
            "database_url": "postgresql+psycopg://local/research",
            "anthropic_api_key": "new-key",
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
    assert "cheap-model" in workspace.config_file.read_text(encoding="utf-8")
    env_text = workspace.env_file.read_text(encoding="utf-8")
    assert "DATABASE_URL=postgresql+psycopg://local/research" in env_text
    assert "ANTHROPIC_API_KEY=new-key" in env_text
