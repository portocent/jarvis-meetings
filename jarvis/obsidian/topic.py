"""Topic notes: the meetings block, the living synthesis, the project link."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .index import (
    MeetingRef,
)
from .managed import (
    _managed_markers,
    _replace_managed_section,
)
from .paths import (
    ObsidianExportError,
    _safe_filename,
    _safe_wikilink_text,
)
from .person import _PEOPLE_FREEFORM_HINT


def _canonicalize_topics_list(raw: list[str]) -> list[str]:
    """Trim, de-dupe (case-insensitively), and order topics for output.

    Pure helper used by both the frontmatter renderer and the inline
    `**Topics:**` line so they agree on the spelling and the order.
    The first spelling wins ("AWS migration" beats a later "AWS
    Migration"), matching `_load_session_topics()`'s de-dupe behavior.
    """
    out: list[str] = []
    seen: set[str] = set()
    for t in raw or []:
        name = str(t or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _topic_filename_stem(topic: str) -> str:
    """Return the sanitized filename stem for a topic note.

    Uses the same sanitization as `_safe_filename` so topics with `/`
    or `:` don't blow up on disk, but keeps the original casing so
    "AWS migration" stays "AWS migration" (not "Aws Migration").

    Empty / whitespace-only input returns "" (NOT the "untitled"
    fallback of `_safe_filename`): callers explicitly check for the
    empty string to decide whether to skip writing a topic note.
    Defaulting to "untitled" would silently create
    `Topics/untitled.md` from junk input, which is exactly what we
    don't want.
    """
    trimmed = (topic or "").strip()
    if not trimmed:
        return ""
    return _safe_filename(trimmed)




def _render_topic_initial(topic: str) -> str:
    """Build the very first version of `Topics/<Topic>.md`.

    Minimal frontmatter (`type: topic`), H1 with the canonical name,
    an empty managed `synthesis` block (filled by the summarize
    pipeline's topic-synthesis pass), and an empty managed `meetings`
    block. The user can add their own context below the hint (open
    questions, related links, sub-topics they want to track) and it
    survives every future export.
    """
    start, end = _managed_markers("synthesis")
    mstart, mend = _managed_markers("meetings")
    return (
        f"---\ntype: topic\n---\n\n"
        f"# {topic}\n\n"
        f"{start}\n_(no synthesis yet — this fills in as meetings touch "
        f"this topic.)_\n{end}\n\n"
        f"{mstart}\n_(no meetings yet — re-summarize a session that "
        f"touches this topic to populate.)_\n{mend}\n\n"
        f"{_PEOPLE_FREEFORM_HINT}\n"
    )


def _render_topic_meetings_block_body(meetings: list[MeetingRef]) -> str:
    """Bullet list for a topic note: `- [[wikilink]] — Xm — Participants — date`.

    Sorted newest-first like the People list, so the most recent
    discussion of the topic shows up at the top. Participants
    summary (excluding "You") is included so the user can scan who
    was involved in each touchpoint.
    """
    if not meetings:
        return (
            "_(no meetings reference this topic yet — re-summarize a "
            "session and re-run `--export-obsidian` to populate.)_"
        )
    by_recency = sorted(
        meetings,
        key=lambda m: (m.started_at or m.date or m.session_id),
        reverse=True,
    )
    lines = []
    for m in by_recency:
        minutes = int(round((m.duration_s or 0.0) / 60.0))
        bits = [f"- [[{m.wikilink_target}]]"]
        if minutes > 0:
            bits.append(f"— {minutes} min")
        people_links = [
            f"[[{_safe_wikilink_text(p) or p}]]"
            for p in m.participants
            if p and p.lower() != "you"
        ]
        if people_links:
            bits.append(f"— {', '.join(people_links)}")
        if m.date:
            bits.append(f"— {m.date}")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def _load_topic_syntheses(session_dir: Path, session_id: str) -> dict[str, str]:
    """Read `<session>.topic_synthesis.json` written by the summarize
    pipeline's topic-synthesis pass.

    Two shapes, both accepted:
      - current:  `{"topics": {topic: prose}, "assignments": {...}}`
      - legacy:   `{topic: prose}` (flat; early sessions only)

    Missing artifact → empty dict (older sessions, or the synthesis
    pass disabled): topic notes keep whatever synthesis they already
    have, byte-for-byte.
    """
    path = session_dir / f"{session_id}.topic_synthesis.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if "topics" in data and isinstance(data["topics"], dict):
        data = data["topics"]
    return {str(k): str(v) for k, v in data.items() if str(v).strip()}


def _load_topic_assignments(
    session_dir: Path, session_id: str
) -> dict[str, str]:
    """Read the `assignments` map from `<session>.topic_synthesis.json`.

    Maps topic → project name as classified by the LLM. Missing or
    malformed artifact → empty dict (no assignment is written, the
    topic's `project:` frontmatter stays untouched).
    """
    path = session_dir / f"{session_id}.topic_synthesis.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    assignments = data.get("assignments")
    if not isinstance(assignments, dict):
        return {}
    return {str(k): str(v) for k, v in assignments.items() if str(v).strip()}


def _upsert_topic_note(
    topic: str,
    meetings_on_topic: list[MeetingRef],
    topics_dir: Path,
    *,
    synthesis: str = "",
    project: str = "",
) -> tuple[Path, bool]:
    """Create-or-refresh `Topics/<Topic>.md` with every meeting tagged with it.

    Same idempotence contract as `_upsert_person_note` and
    `_upsert_daily_note`: only the managed `meetings` (and, when a
    synthesis is provided, `synthesis`) blocks are rewritten;
    everything outside is preserved byte-for-byte. The `project:`
    frontmatter line is also machine-maintained, but ONLY when a
    project assignment is provided (from the LLM classification) and
    the note doesn't already declare a project — first write wins, so
    re-classification churn never moves a topic between projects.

    `topic` is the canonical display name (mixed-case allowed —
    "AWS migration"). The filename uses `_topic_filename_stem()` so
    illegal path chars are stripped without altering the visible
    title.

    When `topics_dir` is the empty Path() (config has
    `topics_subdir = ""`) the caller is responsible for not invoking
    this — we still guard with a clear error so misuse is loud.
    """
    if str(topics_dir) in {"", "."}:
        raise ObsidianExportError(
            "Topic notes are disabled (`[export.obsidian].topics_subdir = \"\"`), "
            "but _upsert_topic_note was invoked. This is a bug in the caller; "
            "the export_session_to_obsidian flow should skip topic upserts "
            "when topics_dir is empty."
        )
    stem = _topic_filename_stem(topic)
    if not stem:
        raise ObsidianExportError(
            f"Topic name is empty or unrepresentable on disk: {topic!r}."
        )
    target = topics_dir / f"{stem}.md"
    created = not target.exists()

    if created:
        text = _render_topic_initial(topic)
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing topic note {target}: {e}"
            ) from e

    body = _render_topic_meetings_block_body(meetings_on_topic)
    text = _replace_managed_section(text, "meetings", "## Meetings\n\n" + body)
    if synthesis.strip():
        text = _replace_managed_section(
            text, "synthesis", "## Synthesis\n\n" + synthesis.strip()
        )
    if project.strip():
        text = _set_topic_frontmatter_project(text, project.strip())

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write topic note {target}: {e}"
        ) from e
    return target, created


def _set_topic_frontmatter_project(text: str, project: str) -> str:
    """Set `project: <name>` in the topic note's frontmatter.

    First write wins: if the frontmatter already declares a project
    (from a previous export or a hand edit), it is left untouched —
    this keeps LLM re-classification churn from bouncing topics
    between project hubs. Malformed/absent frontmatter → no-op.
    """
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return text
    fm = m.group(1)
    if re.search(r"(?m)^project:", fm):
        return text
    lines = fm.splitlines()
    insert_at = 0
    for i, line in enumerate(lines):
        if line.startswith("type:"):
            insert_at = i + 1
            break
    lines.insert(insert_at, f"project: {project}")
    return "---\n" + "\n".join(lines) + "\n---\n" + text[m.end():]


def _read_topic_frontmatter_project(note: Path) -> str:
    """`project:` value from a topic note's frontmatter, or "".

    Only the first ~1200 chars are scanned — frontmatter is at the top.
    """
    try:
        text = note.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r"(?m)^project:\s*(.+)$", text[:1200])
    if not m:
        return ""
    # Hand edits may write `project: "[[X]]"`; the hub name is X.
    value = m.group(1).strip().strip("\"'").removeprefix("[[").removesuffix("]]")
    return value.split("|")[0].strip()
