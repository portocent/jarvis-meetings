"""The architecture note and the architecture section of a meeting note."""

from __future__ import annotations

from typing import Any

from ..people import Person
from .index import (
    _date_from_session_id,
)
from .inputs import SessionInputs, _meeting_filename
from .paths import (
    _safe_wikilink_text,
)
from .tasks_format import render_task_sections
from .wikilinks import (
    Participant,
    _extended_name_lookup,
    _name_to_participant_index,
    _wikilink_name,
    _wikilink_names_in_text,
)


def _render_architecture_section(
    architecture: dict[str, Any],
    architecture_md: str,
    lookup: dict[str, Participant],
    task_format: str = "legacy",
    session_id: str = "",
) -> str:
    """Render the architecture second-pass output into stable Obsidian markdown."""
    if not architecture:
        return architecture_md.strip() + "\n" if architecture_md.strip() else ""

    parts = ["## Architecture", ""]

    topics = _dict_items(architecture.get("architecture_topics"))
    if topics:
        parts.extend(["### Architecture Topics", ""])
        for item in topics:
            title = str(item.get("title") or "").strip()
            summary = str(item.get("summary") or "").strip()
            if not title and not summary:
                continue
            bits = [f"- **{item.get('id') or '?'}**"]
            if title:
                bits.append(f"— {_wikilink_names_in_text(title, lookup)}")
            if summary:
                bits.append(f"— {_wikilink_names_in_text(summary, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    decisions = _dict_items(architecture.get("architecture_decisions"))
    if decisions:
        parts.extend(["### Decisions And Pending Decisions", ""])
        for item in decisions:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            bits = [
                f"- **{item.get('id') or '?'}**",
                f"— {_wikilink_names_in_text(text, lookup)}",
            ]
            status = str(item.get("status") or "").strip()
            if status:
                bits.append(f"— status: {status}")
            rationale = str(item.get("rationale") or "").strip()
            if rationale:
                bits.append(f"— {_wikilink_names_in_text(rationale, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    risks = _dict_items(architecture.get("risks"))
    if risks:
        parts.extend(["### Risks And Trade-offs", ""])
        for item in risks:
            risk = str(item.get("risk") or "").strip()
            if not risk:
                continue
            bits = [
                f"- **{item.get('id') or '?'}**",
                f"— {_wikilink_names_in_text(risk, lookup)}",
            ]
            impact = str(item.get("impact") or "").strip()
            if impact:
                bits.append(f"— impact: {_wikilink_names_in_text(impact, lookup)}")
            mitigation = str(item.get("mitigation") or "").strip()
            if mitigation:
                bits.append(
                    f"— mitigation: {_wikilink_names_in_text(mitigation, lookup)}"
                )
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    tasks = _dict_items(architecture.get("architecture_tasks"))
    if tasks and task_format == "structured":
        section = render_task_sections(
            tasks, lookup, namespace="aa", session_id=session_id,
            mine_heading="### Architecture Tasks",
            others_heading="### Others' architecture tasks",
            assignee_key="owner", why_key="rationale",
        )
        if section:
            parts.append(section)
    elif tasks:
        parts.extend(["### Architecture Tasks", ""])
        for item in tasks:
            task = str(item.get("task") or "").strip()
            if not task:
                continue
            bits = [f"- [ ] {_wikilink_names_in_text(task, lookup)}"]
            priority = str(item.get("priority") or "").strip()
            if priority:
                bits.append(f"[priority:: {priority}]")
            due = str(item.get("due") or "").strip()
            if due:
                bits.append(f"[due:: {due}]")
            rationale = str(item.get("rationale") or "").strip()
            if rationale:
                bits.append(f"— {_wikilink_names_in_text(rationale, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    questions = _dict_items(architecture.get("open_questions"))
    if questions:
        parts.extend(["### Open Questions", ""])
        for item in questions:
            question = str(item.get("question") or "").strip()
            if not question:
                continue
            bits = [
                f"- **{item.get('id') or '?'}**",
                f"— {_wikilink_names_in_text(question, lookup)}",
            ]
            why = str(item.get("why_it_matters") or "").strip()
            if why:
                bits.append(f"— {_wikilink_names_in_text(why, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _append_architecture_metadata(
    bits: list[str],
    item: dict[str, Any],
    lookup: dict[str, Participant],
) -> None:
    evidence = str(item.get("evidence") or "").strip()
    if evidence:
        bits.append(f"— evidence: {evidence}")
    owner = str(item.get("owner") or "").strip()
    if owner:
        bits.append(f"— owner: {_wikilink_name(owner, lookup)}")
    ts = str(item.get("source_ts") or "").strip()
    if ts:
        bits.append(f"`[{ts}]`")


def _render_architecture_note(
    inputs: SessionInputs,
    participants: list[Participant],
    people_catalog: dict[str, Person] | None = None,
    meeting_ref: str = "",
    task_format: str = "legacy",
) -> str:
    """Compose a STANDALONE architecture note that links to its meeting.

    Returns "" when the session has no architecture content, so the caller
    can skip writing a file. The note never touches / duplicates the meeting
    note: it only references it via a `[[wikilink]]`.
    """
    body_lookup = (
        _extended_name_lookup(participants, people_catalog)
        if people_catalog is not None
        else _name_to_participant_index(participants)
    )

    section = _render_architecture_section(
        inputs.architecture,
        inputs.architecture_md,
        body_lookup,
        task_format=task_format,
        session_id=inputs.session_id,
    )
    if not section.strip():
        return ""

    title = (inputs.meta.get("meeting_title") or "").strip() or "(untitled meeting)"
    meeting_ref = meeting_ref or _meeting_filename(inputs)[: -len(".md")]
    meeting_wikilink = f"[[{_safe_wikilink_text(meeting_ref)}]]"

    pieces: list[str] = [
        _render_architecture_frontmatter(inputs, meeting_ref),
        f"# Architecture — {title}\n",
        f"> [!info] Source meeting\n> {meeting_wikilink}\n",
        section,
    ]
    return "\n".join(p for p in pieces if p)


def _render_architecture_frontmatter(inputs: SessionInputs, meeting_ref: str) -> str:
    date = _date_from_session_id(inputs.session_id) or ""
    lines = ["---", "type: architecture"]
    lines.append(f"session_id: {inputs.session_id}")
    if date:
        lines.append(f"date: {date}")
    lines.append(f'meeting: "[[{_safe_wikilink_text(meeting_ref)}]]"')
    lines.append("tags:")
    lines.append("  - architecture")
    lines.append("---\n")
    return "\n".join(lines)
