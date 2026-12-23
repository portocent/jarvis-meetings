"""The meeting note: frontmatter, summary, decisions, action items, participants."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..people import Person
from .architecture import _render_architecture_section
from .index import (
    _date_from_session_id,
    _format_hms,
    _yaml_list,
    _yaml_str,
)
from .inputs import SessionInputs
from .managed import (
    _managed_markers,
)
from .paths import (
    _safe_wikilink_text,
)
from .tasks_format import render_task_sections
from .topic import _canonicalize_topics_list, _topic_filename_stem
from .wikilinks import (
    Participant,
    _embed_transcript,
    _extended_name_lookup,
    _extract_transcript_block,
    _name_to_participant_index,
    _wikilink,
    _wikilink_name,
    _wikilink_names_in_text,
    _wikilink_transcript,
)


def _find_existing_meeting(meetings_dir: Path, session_id: str) -> Path | None:
    """Locate an existing meeting note for `session_id` under `meetings_dir`.

    Matches the `session_id` frontmatter field (NOT the filename), and
    searches subfolders too. The exporter used to write to
    `meetings_dir/<filename>` only, so a note the user later moved into
    a subfolder (or renamed) got silently duplicated on re-export.
    Matching by session id makes re-exports update the note in place,
    wherever it lives now.

    Returns the existing path, or `None` when this session has no note
    yet (the caller then uses the default root-level filename).
    """
    if not meetings_dir.exists():
        return None
    quoted = f'session_id: "{session_id}"'
    bare = f"session_id: {session_id}"
    for p in sorted(meetings_dir.rglob("*.md")):
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:1200]
        except OSError:
            continue
        if quoted in head or bare in head:
            return p
    return None


def _free_meeting_path(meetings_dir: Path, filename: str) -> Path:
    """Return `meetings_dir/filename`, or `<stem> (2).md`, `(3)`… if taken.

    Only called when no note carries this session's id, so a file already
    at the default path belongs to another session (e.g. a meeting
    recorded twice under the same title) and must not be overwritten.
    """
    path = meetings_dir / filename
    stem, n = path.stem, 2
    while path.exists():
        path = meetings_dir / f"{stem} ({n}).md"
        n += 1
    return path


def _render_frontmatter(
    inputs: SessionInputs,
    participants: list[Participant],
) -> str:
    """Build the YAML frontmatter block.

    Includes only fields with non-empty values so the user doesn't see
    `language: ""` noise. `tags` are bare strings (no `#`) because
    Obsidian's frontmatter tag list uses bare names; inline tags inside
    the body would use `#meeting`, but we keep tagging exclusively in
    frontmatter for cleanness.
    """
    meta = inputs.meta
    date = _date_from_session_id(inputs.session_id)
    started_at = str(meta.get("started_at") or "").strip()
    duration_s = float(meta.get("duration_s") or 0.0)
    language = str(meta.get("language") or "").strip().lower()
    source_app = str(meta.get("source_app") or "").strip()

    lines = ["---"]
    if date:
        lines.append(f"date: {date}")
        # Bases/queries group by these (e.g. `month: 2026-09`); cheap to
        # always emit when a date exists.
        lines.append(f"year: {date[:4]}")
        lines.append(f"month: {date[:7]}")
    if started_at:
        lines.append(f"started_at: {_yaml_str(started_at)}")
    if duration_s > 0:
        lines.append(f"duration: {_yaml_str(_format_hms(duration_s))}")
        lines.append(f"duration_s: {int(round(duration_s))}")
    if language:
        lines.append(f"language: {_yaml_str(language)}")
    if source_app:
        lines.append(f"source_app: {_yaml_str(source_app)}")
    lines.append(f"session_id: {_yaml_str(inputs.session_id)}")
    workstream = _topic_filename_stem(str(meta.get("workstream") or ""))
    if workstream:
        lines.append(f"workstream: {_yaml_str(f'[[{workstream}]]')}")

    wikilinked = [
        f"[[{_safe_wikilink_text(p.display_name) or p.display_name}]]"
        for p in participants if not p.is_self
    ]
    lines.append(f"participants: {_yaml_list(wikilinked)}")

    # Topics in frontmatter mirror the inline `**Topics:**` line, as
    # wikilinks so Obsidian properties count them as graph links.
    topic_links = [
        f"[[{stem}]]"
        for stem in map(_topic_filename_stem, _canonicalize_topics_list(inputs.topics))
        if stem
    ]
    if topic_links:
        lines.append(f"topics: {_yaml_list(topic_links)}")

    tags = ["meeting"]
    if source_app:
        tags.append(f"source/{_safe_wikilink_text(source_app).lower()}")
    if language:
        tags.append(f"lang/{language}")
    lines.append(f"tags: {_yaml_list(tags)}")
    lines.append("---\n")
    return "\n".join(lines)


def _render_topics_inline(
    topics: list[str],
    topics_subdir_enabled: bool,
) -> str:
    """Render the `**Topics:** [[X]] · [[Y]]` line that lives below the title.

    The wikilinks point at ``Topics/<Name>`` so they resolve to the
    standalone topic notes when those exist. When `topics_subdir_enabled`
    is False we still emit the line so the user sees the topics, but
    we use plain Obsidian wikilinks (``[[Name]]``) instead of folder-
    qualified ones — Obsidian will resolve them if any note with that
    name exists elsewhere in the vault, and leave them as unresolved
    refs (visible in graph) otherwise.
    """
    cleaned = _canonicalize_topics_list(topics)
    if not cleaned:
        return ""
    links = []
    for t in cleaned:
        stem = _topic_filename_stem(t)
        if not stem:
            continue
        if topics_subdir_enabled:
            # Folder-qualified wikilink so Obsidian targets exactly our
            # Topics/<X>.md and not a same-named note somewhere else.
            links.append(f"[[Topics/{stem}|{t}]]")
        else:
            links.append(f"[[{stem}|{t}]]")
    if not links:
        return ""
    return "**Topics:** " + " · ".join(links) + "\n"


def _render_decisions(
    decisions: list[dict[str, Any]],
    lookup: dict[str, Participant],
) -> str:
    if not decisions:
        return ""
    parts = ["## Decisions", ""]
    for d in decisions:
        text = str(d.get("text") or "").strip()
        if not text:
            continue
        linked_text = _wikilink_names_in_text(text, lookup)
        bits = [f"- **{d.get('id') or '?'}** — {linked_text}"]
        owner = (d.get("owner") or "").strip() if isinstance(d.get("owner"), str) else ""
        if owner:
            bits.append(f"— owner: {_wikilink_name(owner, lookup)}")
        ts = str(d.get("source_ts") or "").strip()
        if ts:
            bits.append(f"`[{ts}]`")
        parts.append(" ".join(bits))
    parts.append("")
    return "\n".join(parts)


_TOPIC_STATE_LABELS = (
    ("avance", "Progress"),
    ("decisiones", "Decisions"),
    ("bloqueos", "Blockers"),
    ("abierto", "Open"),
    ("esperando_a", "Waiting on"),
    ("proximo_hito", "Next milestone"),
)


def _render_topic_state(
    state: dict[str, Any],
    lookup: dict[str, Participant],
    topics_subdir_enabled: bool,
) -> str:
    """Per-topic state extracted by the synthesis pass, in a managed block
    that Working Helper reads to update each topic's state note."""
    parts: list[str] = []
    for topic, fields in state.items():
        stem = _topic_filename_stem(str(topic))
        if not stem or not isinstance(fields, dict):
            continue
        link = f"[[Topics/{stem}|{topic}]]" if topics_subdir_enabled else f"[[{stem}|{topic}]]"
        lines = [f"### {link}"]
        for key, label in _TOPIC_STATE_LABELS:
            f = fields.get(key)
            if isinstance(f, dict) and str(f.get("text") or "").strip():
                ts = f" `[{f['source_ts']}]`" if f.get("source_ts") else ""
                text = _wikilink_names_in_text(str(f["text"]).strip(), lookup)
                lines.append(f"- **{label}:** {text}{ts}")
        if len(lines) > 1:
            parts.append("\n".join(lines))
    if not parts:
        return ""
    start, end = _managed_markers("topic-state")
    return f"{start}\n## Topic state\n\n" + "\n\n".join(parts) + f"\n{end}\n"


def _render_bookmarks(
    bookmarks: list[dict[str, Any]],
    lookup: dict[str, Participant],
) -> str:
    """Render the bookmarks section with `^bkN` block anchors.

    Each bookmark becomes a bullet with the offset (when available),
    its label, and an Obsidian block anchor so notes elsewhere in the
    vault can deep-link to a specific moment:

        ``[[2026-05-21 Benny catchup#^bk1]]``

    Bookmarks without a `label` or `offset_s` still get an anchor; the
    user can rename them later in Obsidian without breaking links.
    Labels are scanned for participant mentions and auto-wikilinked
    via `_wikilink_names_in_text()` so a bookmark labeled "Benny
    explains pricing" becomes `[[Benny]] explains pricing` in the
    rendered note.
    """
    if not bookmarks:
        return ""
    parts = ["## Bookmarks", ""]
    for i, bm in enumerate(bookmarks, start=1):
        bits = ["- "]
        offset_s = bm.get("offset_s")
        if isinstance(offset_s, (int, float)) and offset_s > 0:
            bits.append(f"`[{_format_hms(float(offset_s))}]` ")
        ts = str(bm.get("ts") or "").strip()
        if ts and not (isinstance(offset_s, (int, float)) and offset_s > 0):
            bits.append(f"`{ts}` ")
        label = str(bm.get("label") or "").strip()
        if label:
            bits.append(_wikilink_names_in_text(label, lookup))
        else:
            bits.append("_(no label)_")
        bits.append(f" ^bk{i}")
        parts.append("".join(bits))
    parts.append("")
    return "\n".join(parts)


def _render_action_items(
    actions: list[dict[str, Any]],
    lookup: dict[str, Participant],
    auto_check_others_tasks: bool = True,
    task_format: str = "legacy",
    session_id: str = "",
) -> str:
    r"""Render action items as Obsidian-Tasks-compatible checkboxes.

    With ``task_format="structured"`` the lines come from
    `tasks_format.render_task_sections`: own tasks stay under
    ``## Action items``, other people's go to ``## Others' action items``.
    The legacy text below describes the default format.

    Syntax: ``- [ ] <task> [due:: <date>] — [[Assignee]] `[ts]` ``.
    The ``[due:: ...]`` inline field is what the Tasks plugin reads, so
    the user gets a unified TODO view across all their meetings for
    free, without us shipping the plugin ourselves.

    The vault is personal: nobody else can check off tasks in it, so
    tasks assigned to OTHERS would sit `- [ ]` forever and re-flood
    the "not done" views. With `auto_check_others` (default on) they
    are rendered pre-checked — informational, invisible to `not done`
    queries. The user's own tasks (and unassigned ones, which the user
    has to triage) stay `- [ ]`.
    """
    if not actions:
        return ""
    if task_format == "structured":
        return render_task_sections(
            actions, lookup, namespace="a", session_id=session_id,
            mine_heading="## Action items",
            others_heading="## Others' action items",
        )
    parts = ["## Action items", ""]
    for a in actions:
        task = str(a.get("task") or "").strip()
        if not task:
            continue
        assignee = (a.get("assignee") or "").strip() if isinstance(a.get("assignee"), str) else ""
        mine = not assignee
        if assignee:
            participant = lookup.get(assignee.casefold())
            mine = (
                participant is None and assignee.casefold() == "you"
            ) or (participant is not None and participant.is_self)
        mark = "x" if (auto_check_others_tasks and not mine) else " "
        linked_task = _wikilink_names_in_text(task, lookup)
        bits = [f"- [{mark}] {linked_task}"]
        due = (a.get("due") or "").strip() if isinstance(a.get("due"), str) else ""
        if due:
            bits.append(f"[due:: {due}]")
        assignee = (a.get("assignee") or "").strip() if isinstance(a.get("assignee"), str) else ""
        if assignee:
            bits.append(f"— {_wikilink_name(assignee, lookup)}")
        ts = str(a.get("source_ts") or "").strip()
        if ts:
            bits.append(f"`[{ts}]`")
        parts.append(" ".join(bits))
    parts.append("")
    return "\n".join(parts)


def _render_participants_section(participants: list[Participant]) -> str:
    if not participants:
        return ""
    bits = ["## Participants", ""]
    for p in participants:
        bits.append(f"- {_wikilink(p)}")
    bits.append("")
    return "\n".join(bits)


def _render_summary_callout(summary_text: str) -> str:
    if not summary_text:
        return ""
    body = "\n".join("> " + line if line else ">" for line in summary_text.splitlines())
    return "> [!summary]\n" + body + "\n"


def _render_context_line(
    session_id: str, projects: list[str], workstream: str = ""
) -> str:
    """`**Workstream:** [[W]] · **Day:** [[YYYY-MM-DD]] · **Project:** [[X]]` —
    links the meeting up to its hubs so none is reachable only by search."""
    parts = []
    if _topic_filename_stem(workstream):
        parts.append(f"**Workstream:** [[{_topic_filename_stem(workstream)}]]")
    date = _date_from_session_id(session_id)
    if date:
        parts.append(f"**Day:** [[{date}]]")
    links = [f"[[{s}]]" for s in map(_topic_filename_stem, projects) if s]
    if links:
        parts.append("**Project:** " + ", ".join(links))
    return " · ".join(parts) + "\n" if parts else ""


def _render_meeting_note(
    inputs: SessionInputs,
    participants: list[Participant],
    transcript_mode: str,
    topics_subdir_enabled: bool = True,
    people_catalog: dict[str, Person] | None = None,
    auto_check_others_tasks: bool = True,
    projects: list[str] | None = None,
    task_format: str = "legacy",
) -> str:
    """Compose the full markdown body of one meeting note.

    `people_catalog` lets us auto-wikilink mentions of non-participant
    people (e.g. "Add a comment to Benny" said by you when Benny
    wasn't on the call). When `None`, only meeting participants are
    linkable inside free-form text fields.
    """
    # Transcript turn headers are STRICTLY participants — we never
    # want to rewrite a SPEAKER label to someone who wasn't on the
    # call. So keep the narrow lookup for that, and use the extended
    # one (participants + full catalog) for free-form text fields
    # like action item bodies, decision text, and bookmark labels.
    transcript_lookup = _name_to_participant_index(participants)
    body_lookup = (
        _extended_name_lookup(participants, people_catalog)
        if people_catalog is not None
        else transcript_lookup
    )

    title = (inputs.meta.get("meeting_title") or "").strip() or "(untitled meeting)"

    transcript_raw = _extract_transcript_block(inputs.md_path)
    transcript_linked = (
        _wikilink_transcript(transcript_raw, transcript_lookup)
        if transcript_raw else ""
    )

    pieces: list[str] = [
        _render_frontmatter(inputs, participants),
        f"# {title}\n",
        _render_summary_callout(inputs.summary_text),
        _render_topics_inline(inputs.topics, topics_subdir_enabled),
        _render_context_line(
            inputs.session_id, projects or [], str(inputs.meta.get("workstream") or "")
        ),
        _render_participants_section(participants),
        _render_decisions(inputs.decisions, body_lookup),
        _render_topic_state(inputs.topic_state, body_lookup, topics_subdir_enabled),
        _render_action_items(
            inputs.action_items, body_lookup, auto_check_others_tasks,
            task_format=task_format, session_id=inputs.session_id,
        ),
        _render_architecture_section(
            inputs.architecture,
            inputs.architecture_md,
            body_lookup,
            task_format=task_format,
            session_id=inputs.session_id,
        ),
        _render_bookmarks(inputs.bookmarks, body_lookup),
        _embed_transcript(transcript_linked, transcript_mode),
    ]
    return "\n".join(p for p in pieces if p)
