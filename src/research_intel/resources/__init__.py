"""Access immutable prompts, templates, and web assets shipped in the wheel."""

from __future__ import annotations

from importlib.resources import files
from importlib.resources.abc import Traversable


def prompts_root() -> Traversable:
    return files("research_intel.resources").joinpath("prompts")


def resource_text(*parts: str) -> str:
    return files("research_intel.resources").joinpath(*parts).read_text(encoding="utf-8")
