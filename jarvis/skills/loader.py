"""Loader and runner for Markdown-based Jarvis skills.

Skills decouple prompt definitions, instructions, and output schemas from Python
code, allowing contributors and users to edit or add skills as simple `.md` files.

Each skill can have optional YAML frontmatter with metadata:
---
name: summarize
description: "Generates structured meeting summary"
version: "1.0.0"
model_settings:
  temperature: 0.2
parameters:
  - language
  - separator
user_template: |
  Meeting transcript follows...
---
System prompt instructions here...
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent
USER_SKILLS_DIR = Path("~/.config/jarvis/skills").expanduser()

_IDENTIFIER_PATTERN = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def _interpolate(template: str, kwargs: dict[str, Any]) -> str:
    """Substitute `{key}` placeholders with `str(value)`.

    Literal braces are safe: only `{identifier}` patterns are touched, so
    JSON schema braces in the template survive verbatim.

    Double braces are un-escaped **on the template only, before
    substitution**, so the Python-format-style constants we keep as
    fallbacks (`DEFAULT_SYSTEM_PROMPT` and friends) render correctly.
    Doing the un-escape after substitution would corrupt the *injected*
    values — a transcript containing Jinja (`{{ var }}`) or nested JSON
    (`}}`) would reach the model silently mangled.
    """
    if not template:
        return ""

    def replacer(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in kwargs:
            return str(kwargs[key])
        return match.group(0)

    if "{{" in template or "}}" in template:
        template = template.replace("{{", "{").replace("}}", "}")
    return _IDENTIFIER_PATTERN.sub(replacer, template)


@dataclass
class Skill:
    """Represents a discrete capability defined in a Markdown skill file."""

    name: str
    description: str = ""
    version: str = "1.0.0"
    author: str = ""
    model_settings: dict[str, Any] = field(default_factory=dict)
    parameters: list[str] = field(default_factory=list)
    user_template: str = ""
    system_prompt: str = ""
    path: Path | None = None
    is_custom: bool = False

    def render_system(self, **kwargs: Any) -> str:
        """Render the system prompt with given variables."""
        return _interpolate(self.system_prompt, kwargs)

    def render_user(self, **kwargs: Any) -> str:
        """Render the user prompt template with given variables."""
        return _interpolate(self.user_template, kwargs)

    def render(self, **kwargs: Any) -> tuple[str, str]:
        """Render both system prompt and user prompt."""
        return self.render_system(**kwargs), self.render_user(**kwargs)


_SKILLS_CACHE: dict[str, Skill] = {}


def parse_skill_text(content: str, path: Path | None = None, is_custom: bool = False) -> Skill:
    """Parse a Markdown string (with optional YAML frontmatter) into a Skill object."""
    metadata: dict[str, Any] = {}
    body = content

    if content.startswith("---\n") or content.startswith("---\r\n"):
        lines = content.splitlines(keepends=True)
        end_idx = -1
        for idx, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                end_idx = idx
                break
        if end_idx != -1:
            fm_text = "".join(lines[1:end_idx])
            body = "".join(lines[end_idx + 1:]).lstrip("\r\n")
            try:
                metadata = yaml.safe_load(fm_text) or {}
            except Exception:
                metadata = {}

    name = metadata.get("name") or (path.stem if path else "unnamed")
    return Skill(
        name=name,
        description=str(metadata.get("description", "")),
        version=str(metadata.get("version", "1.0.0")),
        author=str(metadata.get("author", "")),
        model_settings=metadata.get("model_settings", {}) or {},
        parameters=metadata.get("parameters", []) or [],
        user_template=metadata.get("user_template", "").strip(),
        system_prompt=body.strip(),
        path=path,
        is_custom=is_custom,
    )


def load_skill(
    name: str,
    fallback_prompt: str = "",
    custom_dir: Path | None = None,
    use_cache: bool = True,
) -> Skill:
    """Load a skill by name following the resolution hierarchy:

    1. custom_dir / f"{name}.md" (if provided)
    2. ~/.config/jarvis/skills / f"{name}.md" (user overrides)
    3. jarvis/skills / f"{name}.md" (in-tree built-ins)
    4. fallback_prompt (if provided)

    Raises FileNotFoundError if skill does not exist and no fallback is given.
    """
    cache_key = f"{custom_dir}:{name}"
    if use_cache and cache_key in _SKILLS_CACHE:
        return _SKILLS_CACHE[cache_key]

    # 1. Custom directory
    if custom_dir:
        cand = custom_dir / f"{name}.md"
        if cand.is_file():
            skill = parse_skill_text(cand.read_text(encoding="utf-8"), path=cand, is_custom=True)
            if use_cache:
                _SKILLS_CACHE[cache_key] = skill
            return skill

    # 2. User ~/.config/jarvis/skills
    user_cand = USER_SKILLS_DIR / f"{name}.md"
    if user_cand.is_file():
        skill = parse_skill_text(user_cand.read_text(encoding="utf-8"), path=user_cand, is_custom=True)
        if use_cache:
            _SKILLS_CACHE[cache_key] = skill
        return skill

    # 3. Built-in
    builtin_cand = BUILTIN_SKILLS_DIR / f"{name}.md"
    if builtin_cand.is_file():
        skill = parse_skill_text(builtin_cand.read_text(encoding="utf-8"), path=builtin_cand, is_custom=False)
        if use_cache:
            _SKILLS_CACHE[cache_key] = skill
        return skill

    # 4. Fallback string
    if fallback_prompt:
        skill = Skill(name=name, system_prompt=fallback_prompt)
        if use_cache:
            _SKILLS_CACHE[cache_key] = skill
        return skill

    raise FileNotFoundError(
        f"Skill '{name}' not found in user directory ({USER_SKILLS_DIR}) "
        f"nor built-in directory ({BUILTIN_SKILLS_DIR})."
    )


def list_skills(custom_dir: Path | None = None) -> list[Skill]:
    """Return all available skills discovered in built-in and user directories."""
    skills_by_name: dict[str, Skill] = {}

    # Built-in first
    if BUILTIN_SKILLS_DIR.is_dir():
        for p in sorted(BUILTIN_SKILLS_DIR.glob("*.md")):
            skill = parse_skill_text(p.read_text(encoding="utf-8"), path=p, is_custom=False)
            skills_by_name[skill.name] = skill

    # User overrides
    if USER_SKILLS_DIR.is_dir():
        for p in sorted(USER_SKILLS_DIR.glob("*.md")):
            skill = parse_skill_text(p.read_text(encoding="utf-8"), path=p, is_custom=True)
            skills_by_name[skill.name] = skill

    # Custom dir overrides
    if custom_dir and custom_dir.is_dir():
        for p in sorted(custom_dir.glob("*.md")):
            skill = parse_skill_text(p.read_text(encoding="utf-8"), path=p, is_custom=True)
            skills_by_name[skill.name] = skill

    return sorted(skills_by_name.values(), key=lambda s: s.name)


def clear_skills_cache() -> None:
    """Clear in-memory cache of loaded skills."""
    _SKILLS_CACHE.clear()
