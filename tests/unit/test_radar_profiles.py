from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from research_intel.radar.profiles import ResearchProfileDefinition, load_profile


def _definition(**overrides) -> ResearchProfileDefinition:
    values = {
        "slug": "test-line",
        "name": "Test line",
        "description": "A configurable research direction.",
        "research_questions": ["Can method A help problem B?"],
    }
    values.update(overrides)
    return ResearchProfileDefinition(**values)


def test_profile_hash_is_stable_and_content_sensitive() -> None:
    first = _definition(keywords=["Routing", "routing", " Scheduling "])
    second = _definition(keywords=["Routing", "Scheduling"])
    changed = _definition(keywords=["Routing", "Scheduling", "Simulation"])
    assert first.content_hash() == second.content_hash()
    assert first.content_hash() != changed.content_hash()


def test_profile_requires_research_content() -> None:
    with pytest.raises(ValidationError, match="profile needs at least one"):
        _definition(research_questions=[])


def test_profile_rejects_ambiguous_anchor() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        _definition(anchors=[{"role": "foundational", "paper_id": 1, "doi": "10.1/x"}])


def test_load_profile_rejects_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "profile.yaml"
    path.write_text(
        "slug: sample\nname: Sample\ndescription: Sample line\ndomains: [optimization]\nunknown: true\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_profile(path)

