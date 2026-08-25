from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from research_intel.ingest.manifest import ManifestEntry, SourceRef, load_manifest


def test_entry_requires_a_source() -> None:
    with pytest.raises(ValidationError):
        ManifestEntry(label="none", sources=[])


def test_entry_rejects_duplicate_source() -> None:
    with pytest.raises(ValidationError, match="more than once"):
        ManifestEntry(
            label="duplicate",
            sources=[
                SourceRef(source="openalex", id="W1"),
                SourceRef(source="openalex", id="W2"),
            ],
        )


def test_manifest_accepts_any_size_and_optional_category(tmp_path: Path) -> None:
    path = tmp_path / "manifest.yaml"
    path.write_text(
        "papers:\n"
        "  - label: one paper\n"
        "    category: watchlist\n"
        "    sources:\n"
        "      - source: openalex\n"
        "        id: W1\n",
        encoding="utf-8",
    )
    manifest = load_manifest(path)
    assert len(manifest.papers) == 1
    assert manifest.papers[0].category == "watchlist"


def test_source_rejects_unknown_adapter() -> None:
    with pytest.raises(ValidationError, match="unsupported source"):
        SourceRef(source="crossref", id="10.1/example")
