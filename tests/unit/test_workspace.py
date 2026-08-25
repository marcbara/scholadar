from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from research_intel import cli
from research_intel.workspace import (
    LEGACY_WORKSPACE_ENV,
    LEGACY_WORKSPACE_MARKER,
    WORKSPACE_ENV,
    WORKSPACE_MARKER,
    discover_workspace,
    initialize_workspace,
    update_env_file,
)


def test_explicit_workspace_wins_over_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_workspace = tmp_path / "from-env"
    explicit = tmp_path / "explicit"
    monkeypatch.setenv(WORKSPACE_ENV, str(env_workspace))

    assert discover_workspace(explicit).root == explicit.resolve()


def test_workspace_is_discovered_from_parent_marker(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "radar")
    nested = workspace.root / "some" / "deep" / "folder"
    nested.mkdir(parents=True)

    assert discover_workspace(cwd=nested).root == workspace.root


def test_legacy_workspace_environment_and_marker_remain_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / LEGACY_WORKSPACE_MARKER).write_text("research-intel-workspace-v1\n", encoding="utf-8")
    monkeypatch.setenv(LEGACY_WORKSPACE_ENV, str(legacy))

    workspace = discover_workspace()

    assert workspace.root == legacy.resolve()
    assert workspace.is_initialized


def test_workspace_rejects_paths_outside_root(tmp_path: Path) -> None:
    workspace = initialize_workspace(tmp_path / "radar")
    with pytest.raises(ValueError, match="outside the workspace"):
        workspace.require_contained(tmp_path / "elsewhere" / "report.md")


def test_init_command_creates_portable_workspace(tmp_path: Path) -> None:
    target = tmp_path / "my-radar"
    result = CliRunner().invoke(cli.app, ["init", str(target)])

    assert result.exit_code == 0, result.output
    assert (target / WORKSPACE_MARKER).is_file()
    assert (target / ".env").is_file()
    assert (target / "config" / "config.yaml").is_file()
    assert (target / "profiles" / "my-research-line.yaml").is_file()
    assert (target / "manifests" / "papers.example.yaml").is_file()
    assert (target / "compose.yaml").is_file()
    assert (target / "start-scholadar.cmd").is_file()
    assert sys.executable in (target / "start-scholadar.cmd").read_text(encoding="utf-8")


def test_env_updates_preserve_unmentioned_secrets(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("DATABASE_URL=old\nANTHROPIC_API_KEY=keep-me\n", encoding="utf-8")

    update_env_file(path, {"DATABASE_URL": "new"})

    assert path.read_text(encoding="utf-8") == "DATABASE_URL=new\nANTHROPIC_API_KEY=keep-me\n"
