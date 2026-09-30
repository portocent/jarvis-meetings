from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.skills import (
    clear_skills_cache,
    list_skills,
    load_skill,
    parse_skill_text,
)


@pytest.fixture(autouse=True)
def _reset_skills_cache():
    clear_skills_cache()
    yield
    clear_skills_cache()


def test_builtin_skills_exist():
    skills = list_skills()
    skill_names = {s.name for s in skills}
    expected = {"summarize", "architecture", "topic_synthesis", "ask", "query_planner"}
    assert expected.issubset(skill_names)


def test_load_summarize_skill():
    skill = load_skill("summarize")
    assert skill.name == "summarize"
    assert "expert meeting note-taker" in skill.system_prompt
    assert "language" in skill.parameters
    assert "separator" in skill.parameters
    assert "transcript_md" in skill.user_template

    system, user = skill.render(
        language="es",
        separator="---JSON---",
        existing_topics="- Topic A\n- Topic B",
        transcript_md="# Transcript",
    )
    assert "Output language: es." in system
    assert "---JSON---" in system
    assert "- Topic A" in system
    # Ensure JSON schema braces inside prompt were not broken
    assert '"decisions": [' in system
    assert "# Transcript" in user


def test_load_architecture_skill():
    skill = load_skill("architecture")
    assert skill.name == "architecture"
    assert "senior software architect" in skill.system_prompt
    assert "language" in skill.parameters

    system, user = skill.render(
        language="en",
        separator="---JSON---",
        summary_md="Summary",
        decisions_json="[]",
        actions_json="[]",
        topics_json="[]",
        transcript_md="# Transcript",
    )
    assert "Output language: en." in system
    assert "---JSON---" in system
    assert '"architecture_topics": [' in system
    assert "EXISTING SUMMARY:\nSummary" in user


def test_load_ask_skill():
    skill = load_skill("ask")
    assert skill.name == "ask"
    assert "meticulous assistant" in skill.system_prompt
    rendered = skill.render_system(
        today_date="2026-09-30",
        yesterday_date="2026-09-29",
        week_ago_date="2026-09-23",
    )
    assert "Today is 2026-09-30." in rendered
    assert "Yesterday was 2026-09-29;" in rendered


def test_load_query_planner_skill():
    skill = load_skill("query_planner")
    assert skill.name == "query_planner"
    assert "query planner for a RAG system" in skill.system_prompt
    rendered = skill.render_system(
        today_date="2026-09-30",
        weekday="Wednesday",
        yesterday_date="2026-09-29",
        week_ago_date="2026-09-23",
        month_start="2026-09-01",
        month_end_estimate="2026-10-01",
        known_sessions="- session_1",
        known_people="- Bob",
    )
    assert "Today is 2026-09-30 (Wednesday)." in rendered
    assert "- session_1" in rendered
    assert "- Bob" in rendered
    assert '"filters": {' in rendered


def test_custom_skill_override(tmp_path: Path):
    custom_dir = tmp_path / "custom_skills"
    custom_dir.mkdir()
    custom_file = custom_dir / "summarize.md"
    custom_file.write_text(
        """---
name: summarize
description: Custom summary
version: 2.0.0
parameters:
  - language
---
Custom prompt in {language}.
""",
        encoding="utf-8",
    )

    skill = load_skill("summarize", custom_dir=custom_dir)
    assert skill.version == "2.0.0"
    assert skill.description == "Custom summary"
    assert skill.is_custom is True
    assert skill.render_system(language="es") == "Custom prompt in es."


def test_skill_fallback_when_not_found():
    skill = load_skill("non_existent", fallback_prompt="Fallback prompt for {target}")
    assert skill.name == "non_existent"
    assert skill.render_system(target="Jarvis") == "Fallback prompt for Jarvis"


def test_skill_not_found_raises():
    with pytest.raises(FileNotFoundError, match="Skill 'unknown_xyz' not found"):
        load_skill("unknown_xyz")


def test_parse_skill_text_without_frontmatter():
    text = "Just a raw system prompt with {variable}."
    skill = parse_skill_text(text)
    assert skill.name == "unnamed"
    assert skill.system_prompt == text
    assert skill.render_system(variable="value") == "Just a raw system prompt with value."


# ---------------------------------------------------------------------------
# Regression: injected values must never be mutated by the loader
# ---------------------------------------------------------------------------


def test_injected_double_braces_survive_substitution():
    """Transcripts carry Jinja/Ansible templates and nested JSON verbatim.

    `_interpolate` un-escapes `{{` -> `{` to support the Python-format
    fallback constants. If that un-escape runs *after* substitution it
    corrupts the injected transcript, so the model would be reasoning
    about mangled evidence (silently, with no error).
    """
    skill = parse_skill_text("TRANSCRIPT:\n{transcript_md}")
    injected = 'Alice: add "{{ variable }}" to the playbook. Also {"cfg": {"a": 1}}'
    assert skill.render_system(transcript_md=injected) == f"TRANSCRIPT:\n{injected}"


def test_injected_nested_json_closing_braces_survive():
    """`}}` inside injected content is common and must not collapse to `}`."""
    skill = parse_skill_text("DATA: {payload}")
    injected = '{"topics": {"AWS": "active"}, "decisions": [{"id": "d1"}]}'
    assert skill.render_system(payload=injected) == f"DATA: {injected}"


def test_template_double_braces_are_unescaped():
    """The un-escape applies to the *template* only, for Python-format constants.

    `DEFAULT_SYSTEM_PROMPT` in `pipelines/summarize.py` is written in
    `str.format` style (14 `{{` pairs) and is used as a `load_skill`
    fallback. Rendering it must collapse the escapes to single braces.
    """
    skill = parse_skill_text('Emit {{{{ "k": 1 }}}} for {name}.')
    assert skill.render_system(name="Alice") == 'Emit {{ "k": 1 }} for Alice.'


def test_builtin_summarize_fallback_renders_single_braces():
    """The real fallback constant must render valid JSON, not `{{`. """
    from jarvis.pipelines.summarize import DEFAULT_SYSTEM_PROMPT

    skill = parse_skill_text(DEFAULT_SYSTEM_PROMPT)
    out = skill.render_system(
        language="es", separator="---JSON---", existing_topics="- AWS"
    )
    assert "{{" not in out
    assert '"decisions": [' in out
    assert "Output language: es." in out


def test_builtin_skills_render_without_residual_placeholders():
    """Every `{identifier}` left in a rendered built-in prompt must be intended.

    Guards against typos in the frontmatter `parameters` list silently
    shipping literal `{foo}` to the model.
    """
    from jarvis.skills.loader import _IDENTIFIER_PATTERN

    context = {
        "summarize": {
            "language": "es",
            "separator": "---JSON---",
            "existing_topics": "- AWS",
        },
        "architecture": {"language": "en", "separator": "---JSON---"},
        "ask": {
            "today_date": "2026-09-30",
            "yesterday_date": "2026-09-29",
            "week_ago_date": "2026-09-23",
        },
        "query_planner": {
            "today_date": "2026-09-30",
            "weekday": "Wednesday",
            "yesterday_date": "2026-09-29",
            "week_ago_date": "2026-09-23",
            "month_start": "2026-09-01",
            "month_end_estimate": "2026-10-01",
            "known_sessions": "- session_1",
            "known_people": "- Bob",
        },
        "topic_synthesis": {},
        "judge": {"transcript": "T", "summary": "S", "structured": "{}"},
    }
    for name, kwargs in context.items():
        rendered = load_skill(name).render_system(**kwargs)
        # A `{...}` surviving in a rendered prompt must be JSON punctuation,
        # never a bare identifier — the loader leaves unknown ones untouched.
        for leftover in _IDENTIFIER_PATTERN.findall(rendered):
            assert leftover not in kwargs, (
                f"skill '{name}' left an unsubstituted placeholder: {leftover}"
            )
