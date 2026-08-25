"""Shared versioned prompts for structured output and schema repair.

The provider and cache import the same instances so every effective instruction
has stable provenance and participates in cache invalidation.
"""

from __future__ import annotations

import json

from pydantic import BaseModel

from research_intel.llm.prompts import load_prompt
from research_intel.resources import prompts_root

STRUCTURED_OUTPUT_PROMPT = load_prompt(prompts_root(), "structured_output", "v1")
SCHEMA_REPAIR_PROMPT = load_prompt(prompts_root(), "schema_repair", "v1")


def render_structured_output_prompt(user_prompt: str, response_schema: type[BaseModel]) -> str:
    """Attach the exact canonical JSON Schema to a logical user prompt."""
    schema_json = json.dumps(
        response_schema.model_json_schema(),
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
    )
    return STRUCTURED_OUTPUT_PROMPT.render(
        original_prompt=user_prompt,
        json_schema=schema_json,
    )
