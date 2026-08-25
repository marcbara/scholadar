"""Browser-friendly profile and reference-manifest operations."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from research_intel.ingest.manifest import Manifest, ManifestEntry, SourceRef, load_manifest
from research_intel.radar.profiles import ResearchProfileDefinition, load_profile, upsert_profile
from research_intel.runtime import load_runtime
from research_intel.workspace import WorkspacePaths

_OPENALEX = re.compile(r"^(?:https?://openalex\.org/)?(W\d+)$", re.IGNORECASE)
_ARXIV = re.compile(
    r"^(?:(?:https?://arxiv\.org/(?:abs|pdf)/)|arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+/\d{7})(?:\.pdf)?$",
    re.IGNORECASE,
)
_DOI = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/\S+)$", re.IGNORECASE)


@dataclass(frozen=True)
class SavedProfile:
    definition: ResearchProfileDefinition
    version: int
    created: bool


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")


def parse_reference_lines(value: str) -> list[ManifestEntry]:
    entries: list[ManifestEntry] = []
    seen: set[tuple[str, str]] = set()
    for raw in value.splitlines():
        item = raw.strip().rstrip(",;")
        if not item:
            continue
        openalex = _OPENALEX.fullmatch(item)
        arxiv = _ARXIV.fullmatch(item)
        doi = _DOI.fullmatch(item)
        if openalex:
            source, identifier = "openalex", openalex.group(1).upper()
        elif arxiv:
            source, identifier = "arxiv", re.sub(r"v\d+$", "", arxiv.group(1), flags=re.I)
        elif doi:
            source, identifier = "openalex", f"https://doi.org/{doi.group(1).lower()}"
        else:
            raise ValueError(
                f"Could not recognize reference {item!r}. Use a DOI, OpenAlex W… ID, or arXiv ID."
            )
        key = (source, identifier.casefold())
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            ManifestEntry(
                label=item,
                category="known_reference",
                sources=[SourceRef(source=source, id=identifier)],
            )
        )
    return entries


def reference_text(workspace: WorkspacePaths, definition: ResearchProfileDefinition) -> str:
    if not definition.reference_manifest:
        return ""
    path = workspace.resolve_user_path(definition.reference_manifest)
    if not path.is_file():
        return ""
    manifest = load_manifest(path)
    return "\n".join(reference.id for entry in manifest.papers for reference in entry.sources)


def form_payload(
    form: Any,
    *,
    workspace: WorkspacePaths,
    existing_slug: str | None = None,
) -> tuple[ResearchProfileDefinition, list[ManifestEntry]]:
    name = str(form.get("name", "")).strip()
    slug = existing_slug or slugify(name)
    if not slug:
        raise ValueError("Give the research line a name so Scholadar can create its identifier.")
    existing: dict[str, Any] = {}
    existing_path = workspace.profile_path(slug)
    if existing_slug is None and existing_path.is_file():
        raise ValueError(
            f"A research line named {slug!r} already exists. Open it from the radar and choose Edit."
        )
    if existing_path.is_file():
        existing = load_profile(existing_path).model_dump(mode="json")
    list_fields = (
        "research_questions",
        "problem_classes",
        "methods",
        "domains",
        "adjacent_domains",
        "current_hypotheses",
        "desired_capabilities",
        "keywords",
        "exclusions",
        "practical_constraints",
    )
    payload: dict[str, Any] = {
        **existing,
        "slug": slug,
        "name": name,
        "description": str(form.get("description", "")).strip(),
        "anchors": existing.get("anchors", []),
    }
    for field in list_fields:
        payload[field] = [line.strip() for line in str(form.get(field, "")).splitlines() if line.strip()]
    references = parse_reference_lines(str(form.get("reference_papers", "")))
    if references:
        payload["reference_manifest"] = f"manifests/{slug}-references.yaml"
    else:
        payload["reference_manifest"] = None
    return ResearchProfileDefinition.model_validate(payload), references


def save_profile(
    workspace: WorkspacePaths,
    definition: ResearchProfileDefinition,
    references: list[ManifestEntry],
) -> SavedProfile:
    """Create the DB version before publishing the YAML, fixing the old split save cycle."""
    context = load_runtime(workspace)
    with context.session_factory() as session:
        _profile, version, created = upsert_profile(session, definition)
        session.commit()

    if definition.reference_manifest:
        manifest_path = workspace.require_contained(definition.reference_manifest)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_yaml(manifest_path, Manifest(papers=references).model_dump(mode="json", exclude_none=True))
    output = workspace.profile_path(definition.slug)
    _atomic_yaml(output, definition.model_dump(mode="json", exclude_none=True))
    return SavedProfile(definition=definition, version=version.version, created=created)


def _atomic_yaml(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    temporary.replace(path)
