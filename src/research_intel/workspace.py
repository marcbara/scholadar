"""Workspace discovery and path containment for local-first operation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

WORKSPACE_ENV = "SCHOLADAR_WORKSPACE"
WORKSPACE_MARKER = ".scholadar-workspace"
LEGACY_WORKSPACE_ENV = "RESEARCH_INTEL_WORKSPACE"
LEGACY_WORKSPACE_MARKER = ".research-intel-workspace"


@dataclass(frozen=True)
class WorkspacePaths:
    root: Path

    @property
    def marker(self) -> Path:
        return self.root / WORKSPACE_MARKER

    @property
    def is_initialized(self) -> bool:
        return self.marker.is_file() or (self.root / LEGACY_WORKSPACE_MARKER).is_file()

    @property
    def env_file(self) -> Path:
        return self.root / ".env"

    @property
    def config_file(self) -> Path:
        return self.root / "config" / "config.yaml"

    @property
    def profiles_dir(self) -> Path:
        return self.root / "profiles"

    @property
    def manifests_dir(self) -> Path:
        return self.root / "manifests"

    @property
    def output_dir(self) -> Path:
        return self.root / "output"

    @property
    def fulltext_dir(self) -> Path:
        return self.root / "data" / "fulltext"

    def profile_path(self, slug: str) -> Path:
        return self.profiles_dir / f"{slug}.yaml"

    def resolve_user_path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (self.root / path).resolve()

    def require_contained(self, value: str | Path) -> Path:
        path = self.resolve_user_path(value)
        try:
            path.relative_to(self.root.resolve())
        except ValueError as exc:
            raise ValueError(f"path is outside the workspace: {path}") from exc
        return path


def _find_from(start: Path) -> Path | None:
    current = start.resolve()
    for candidate in (current, *current.parents):
        if any((candidate / marker).is_file() for marker in (WORKSPACE_MARKER, LEGACY_WORKSPACE_MARKER)):
            return candidate
    return None


def discover_workspace(explicit: str | Path | None = None, *, cwd: Path | None = None) -> WorkspacePaths:
    """Resolve the active workspace without depending on the source checkout."""
    if explicit is not None:
        root = Path(explicit).expanduser().resolve()
    elif configured := os.environ.get(WORKSPACE_ENV) or os.environ.get(LEGACY_WORKSPACE_ENV):
        root = Path(configured).expanduser().resolve()
    else:
        start = (cwd or Path.cwd()).resolve()
        found = _find_from(start)
        if found is not None:
            root = found
        # Compatibility for existing source checkouts created before the
        # workspace marker existed. New installations never rely on this.
        elif (start / "config" / "config.yaml").is_file() and (start / "profiles").is_dir():
            root = start
        else:
            root = (Path.home() / ".scholadar").resolve()
    return WorkspacePaths(root=root)


def initialize_workspace(root: str | Path) -> WorkspacePaths:
    workspace = WorkspacePaths(Path(root).expanduser().resolve())
    workspace.root.mkdir(parents=True, exist_ok=True)
    for directory in (
        workspace.config_file.parent,
        workspace.profiles_dir,
        workspace.manifests_dir,
        workspace.output_dir / "radar",
        workspace.fulltext_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    workspace.marker.write_text("scholadar-workspace-v1\n", encoding="utf-8")
    return workspace


def update_env_file(path: Path, updates: dict[str, str]) -> None:
    """Update selected dotenv keys atomically without exposing existing values."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    remaining = dict(updates)
    rendered: list[str] = []
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                rendered.append(f"{key}={remaining.pop(key)}")
                continue
        rendered.append(line)
    if remaining and rendered and rendered[-1] != "":
        rendered.append("")
    rendered.extend(f"{key}={value}" for key, value in remaining.items())
    temp = path.with_suffix(".env.tmp")
    temp.write_text("\n".join(rendered).rstrip() + "\n", encoding="utf-8")
    temp.replace(path)
