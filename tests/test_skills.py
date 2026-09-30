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
