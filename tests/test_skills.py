from __future__ import annotations

import pytest

from jarvis.skills import (
    clear_skills_cache,
    list_skills,
    load_skill,
)


@pytest.fixture(autouse=True)
def _reset_skills_cache():
    clear_skills_cache()
    yield
    clear_skills_cache()


def test_builtin_skills_exist():
    skills = list_skills()
    skill_names = {s.name for s in skills}
    expected = {"summarize", "architecture", "topic_synthesis"}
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
            "meeting_date": "2026-12-08",
            "active_initiatives": "(none)",
        },
        "architecture": {
            "language": "en",
            "separator": "---JSON---",
            "meeting_date": "2026-12-08",
            "active_initiatives": "(none)",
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
