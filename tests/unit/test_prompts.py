from __future__ import annotations

from pathlib import Path

import pytest

from research_intel.llm.prompts import PromptRenderError, load_prompt


@pytest.fixture
def prompts_dir(tmp_path: Path) -> Path:
    (tmp_path / "greeting").mkdir()
    prompt_file = tmp_path / "greeting" / "v1.md"
    prompt_file.write_text(
        "---\n"
        "id: greeting\n"
        "version: v1\n"
        "description: test prompt\n"
        "---\n"
        "Hello ${name}. Here is literal JSON: {\"key\": \"value\", \"braces\": {1,2,3}}.\n"
        "Formula: $$x = a + b$$\n",
        encoding="utf-8",
    )
    return tmp_path


def test_load_and_render(prompts_dir: Path) -> None:
    template = load_prompt(prompts_dir, "greeting", "v1")
    rendered = template.render(name="World")
    assert "Hello World." in rendered
    assert '{"key": "value", "braces": {1,2,3}}' in rendered  # literal braces survive
    assert "$x = a + b$" in rendered  # $$ escapes to a literal $


def test_hash_is_stable_across_loads(prompts_dir: Path) -> None:
    t1 = load_prompt(prompts_dir, "greeting", "v1")
    t2 = load_prompt(prompts_dir, "greeting", "v1")
    assert t1.prompt_hash == t2.prompt_hash


def test_hash_changes_when_file_changes(prompts_dir: Path) -> None:
    t1 = load_prompt(prompts_dir, "greeting", "v1")
    prompt_file = prompts_dir / "greeting" / "v1.md"
    prompt_file.write_text(prompt_file.read_text(encoding="utf-8") + "\nExtra line.\n", encoding="utf-8")
    t2 = load_prompt(prompts_dir, "greeting", "v1")
    assert t1.prompt_hash != t2.prompt_hash


def test_missing_variable_raises_before_any_llm_call(prompts_dir: Path) -> None:
    template = load_prompt(prompts_dir, "greeting", "v1")
    with pytest.raises(PromptRenderError):
        template.render()  # 'name' is not supplied


def test_missing_file_raises(prompts_dir: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_prompt(prompts_dir, "nonexistent", "v1")


def test_mismatched_header_id_raises(tmp_path: Path) -> None:
    (tmp_path / "foo").mkdir()
    (tmp_path / "foo" / "v1.md").write_text(
        "---\nid: wrong_id\nversion: v1\n---\nbody\n", encoding="utf-8"
    )
    with pytest.raises(PromptRenderError):
        load_prompt(tmp_path, "foo", "v1")
