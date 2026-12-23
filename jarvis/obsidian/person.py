"""People notes and their managed meetings block."""

from __future__ import annotations

from pathlib import Path

from ..people import is_unknown_label
from .index import (
    MeetingRef,
    _yaml_list,
    _yaml_str,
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
from .wikilinks import (
    Participant,
)

# Comment dropped just below the closing managed marker on first
# creation. We do NOT write it on every refresh (it lives outside the
# managed block, exactly where the user can keep their own notes), but
# putting it there once nudges new users to discover the contract.
_PEOPLE_FREEFORM_HINT = (
    "<!-- Add your own notes below — Jarvis only refreshes content "
    "between the `jarvis:managed:*` markers above. -->"
)


def _render_person_initial(participant: Participant) -> str:
    """Build the very first version of `People/<canonical>.md`.

    Includes frontmatter (type, aliases, role from the people catalog),
    the H1, an empty managed-meetings block, and a hint comment so the
    user knows where they can safely write their own context. Subsequent
    exports replace only the managed block via `_replace_managed_section`.
    """
    person = participant.person
    aliases: list[str] = []
    if person is not None:
        aliases = [a for a in person.aliases if a]
    elif participant.aliases:
        aliases = list(participant.aliases)
    role = person.role if person is not None else ""

    fm = ["---", "type: person"]
    if aliases:
        fm.append(f"aliases: {_yaml_list(aliases)}")
    if role:
        fm.append(f"role: {_yaml_str(role)}")
    fm.append("---\n")

    start, end = _managed_markers("meetings")
    body = (
        "\n".join(fm)
        + f"\n# {participant.display_name}\n\n"
        + f"{start}\n_(no meetings yet — re-run `--export-obsidian` for a session "
        f"with {participant.display_name} to populate this list.)_\n{end}\n\n"
        + _PEOPLE_FREEFORM_HINT + "\n"
    )
    return body


def _render_meetings_block_body(meetings: list[MeetingRef]) -> str:
    """Build the bullet list that goes inside a person's meetings block.

    Sorted newest-first (matches how `--list-sessions` displays the
    backlog). Each line is `- [[<wikilink>]] — Xm — <date>`; we keep
    the duration in minutes to stay readable when the same person has
    50+ entries.
    """
    if not meetings:
        return (
            "_(no meetings yet — re-run `--export-obsidian` for a session "
            "to populate this list.)_"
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
        if m.date:
            bits.append(f"— {m.date}")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def _upsert_person_note(
    participant: Participant,
    meetings: list[MeetingRef],
    people_dir: Path,
) -> tuple[Path, bool]:
    """Create-or-refresh one `People/<canonical>.md`.

    Returns `(path, created)` where `created` is True the first time
    we write the file (the CLI uses it to differentiate "✨ Benny.md
    created" from "↻ Benny.md refreshed"). The managed `meetings`
    block is always rewritten; everything outside it is preserved
    untouched so the user's hand-written context stays put.
    """
    fname = _safe_filename(participant.display_name) + ".md"
    target = people_dir / fname
    created = not target.exists()

    if created:
        text = _render_person_initial(participant)
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing person note {target}: {e}"
            ) from e

    body = _render_meetings_block_body(meetings)
    text = _replace_managed_section(text, "meetings", "## Meetings\n\n" + body)

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write person note {target}: {e}"
        ) from e
    return target, created




def _person_link(name: str) -> str:
    """`[[Name]]`, except the Unknown sentinel, which has no note to link to."""
    if is_unknown_label(name):
        return name
    return f"[[{_safe_wikilink_text(name) or name}]]"
