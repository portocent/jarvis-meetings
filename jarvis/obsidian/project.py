"""Project and workstream hub notes."""

from __future__ import annotations

from pathlib import Path

from .index import (
    MeetingRef,
    _meetings_for_topic,
)
from .managed import (
    _replace_managed_section,
)
from .paths import (
    ObsidianExportError,
)
from .topic import (
    _read_topic_frontmatter_project,
    _render_topic_meetings_block_body,
    _topic_filename_stem,
)


def _project_membership(
    project_map: dict[str, str], topics_dir: Path
) -> dict[str, str]:
    """Combined topic → project map: static `project_map` (manual config)
    OVERRIDES the `project:` frontmatter each topic carries from the
    LLM's at-birth classification."""
    combined: dict[str, str] = {}
    if str(topics_dir) not in {"", "."} and topics_dir.is_dir():
        for p in topics_dir.glob("*.md"):
            project = _read_topic_frontmatter_project(p)
            if project:
                combined[p.stem] = project
    combined.update(project_map)
    return combined


def _upsert_workstream_note(
    workstream: str, meetings: list[MeetingRef], workstreams_dir: Path
) -> Path:
    """Create-or-refresh `Workstreams/<Name>.md`: hand-written header
    (purpose, project, people) preserved, managed meetings list rewritten."""
    workstreams_dir.mkdir(parents=True, exist_ok=True)
    target = workstreams_dir / f"{_topic_filename_stem(workstream)}.md"
    if target.exists():
        text = target.read_text(encoding="utf-8")
    else:
        text = (
            f"---\ntype: workstream\ntags: [workstream]\n---\n\n# {workstream}\n\n"
            "_(Purpose, project and core people — survives re-exports.)_\n"
        )
    text = _replace_managed_section(
        text, "meetings",
        f"## Meetings ({len(meetings)})\n\n" + _render_topic_meetings_block_body(meetings),
    )
    target.write_text(text, encoding="utf-8")
    return target


def _upsert_project_note(
    project: str,
    mapped_topics: list[str],
    all_meetings: list[MeetingRef],
    projects_dir: Path,
) -> tuple[Path, bool]:
    """Create-or-refresh `Projects/<Project>.md`, a hub for one project.

    Two managed blocks: `topics` (every topic assigned to this project
    via `project_map`, with meeting counts) and `meetings` (union of
    those topics' meetings, deduped by session id, newest first).
    Everything between/outside the markers — including the hand-written
    `## Overview` — is preserved byte-for-byte.

    No LLM cost: the hub is assembled purely from the topic machinery.
    """
    if str(projects_dir) in {"", "."}:
        raise ObsidianExportError(
            "Project notes are disabled (`[export.obsidian].projects_subdir "
            '= ""`), but _upsert_project_note was invoked. Bug in caller.'
        )
    stem = _topic_filename_stem(project)
    if not stem:
        raise ObsidianExportError(
            f"Project name is empty or unrepresentable on disk: {project!r}."
        )
    target = projects_dir / f"{stem}.md"
    created = not target.exists()

    if created:
        text = (
            f"---\ntype: project\ntags: [project]\n---\n\n"
            f"# {project}\n\n"
            f"_(Añade aquí una descripción del proyecto — sobrevive a "
            f"los re-exports.)_\n"
        )
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing project note {target}: {e}"
            ) from e

    # Topics block: one line per mapped topic with its meeting count.
    topic_lines = []
    for t in sorted(mapped_topics, key=str.casefold):
        n = len(_meetings_for_topic(all_meetings, t))
        unit = "meeting" if n == 1 else "meetings"
        topic_lines.append(f"- [[{t}]] — {n} {unit}")
    text = _replace_managed_section(
        text, "topics", "## Topics\n\n" + "\n".join(topic_lines)
    )

    # Meetings block: union of the mapped topics' meetings, deduped by
    # session id (a meeting can carry several topics of one project).
    seen: set[str] = set()
    union: list[MeetingRef] = []
    for t in mapped_topics:
        for m in _meetings_for_topic(all_meetings, t):
            if m.session_id not in seen:
                seen.add(m.session_id)
                union.append(m)
    text = _replace_managed_section(
        text, "meetings", "## Meetings\n\n"
        + _render_topic_meetings_block_body(union)
    )

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write project note {target}: {e}"
        ) from e
    return target, created
