"""Prompt loading and versioning.

Prompts live at prompts/<id>/<version>.md as a small YAML header followed by
the template body. Rendering uses string.Template (`${variable}`), strict:
missing variables raise before any LLM call. Literal braces, JSON, and
formulas need no escaping — only a literal `$` needs `$$`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from pathlib import Path
from string import Template

import yaml

_HEADER_DELIM = "---"


class PromptRenderError(Exception):
    pass


@dataclass(frozen=True)
class PromptTemplate:
    prompt_id: str
    version: str
    description: str
    body: str
    prompt_hash: str

    def render(self, **variables: str) -> str:
        template = Template(self.body)
        try:
            return template.substitute(**variables)
        except KeyError as exc:
            raise PromptRenderError(
                f"Prompt '{self.prompt_id}/{self.version}' is missing variable {exc}"
            ) from exc


def _split_header(raw_text: str) -> tuple[dict, str]:
    lines = raw_text.splitlines()
    if not lines or lines[0].strip() != _HEADER_DELIM:
        raise PromptRenderError("Prompt file must start with a YAML header delimited by '---'")
    try:
        end_idx = lines[1:].index(_HEADER_DELIM) + 1
    except ValueError as exc:
        raise PromptRenderError("Prompt file header is not terminated by '---'") from exc
    header_text = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    header = yaml.safe_load(header_text) or {}
    return header, body


def load_prompt(
    prompts_dir: str | Path | Traversable, prompt_id: str, version: str
) -> PromptTemplate:
    if isinstance(prompts_dir, str | Path):
        path: Path | Traversable = Path(prompts_dir) / prompt_id / f"{version}.md"
    else:
        path = prompts_dir.joinpath(prompt_id, f"{version}.md")
    if not path.is_file():
        raise FileNotFoundError(f"Prompt not found: {path}")
    raw_text = path.read_text(encoding="utf-8")
    header, body = _split_header(raw_text)

    header_id = header.get("id")
    header_version = header.get("version")
    if header_id != prompt_id:
        raise PromptRenderError(
            f"Prompt file {path} declares id='{header_id}', expected '{prompt_id}'"
        )
    if header_version != version:
        raise PromptRenderError(
            f"Prompt file {path} declares version='{header_version}', expected '{version}'"
        )

    prompt_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    return PromptTemplate(
        prompt_id=prompt_id,
        version=version,
        description=header.get("description", ""),
        body=body,
        prompt_hash=prompt_hash,
    )
